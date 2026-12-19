"""The replacements that the replay uses in place of the network services.

ReplayBackendClient replaces the backend model client. The client returns the tool calls of
the saved responses, in the saved order, for each delegation. The client makes no network request.

The client returns a saved response only after the replay has sent every input that the saved call
got before the response. The confirmation check (receptionist/pending_writes.py) reads the transcript
at the moment of each write call, so the write call must come after the same transcript events as
in the saved call. A response that the client returned at once would come before the speech that
the saved call got during the backend request.

RecordingSideband replaces the sideband connection to GPT-Live. The object accepts every
message that a listener sends, for example call.sideband.session.commentary.append(...), and
stores the message with the time. The object sends nothing.

ToolRecorder wraps the function of each tool. The wrapped function runs the real tool function
and stores the tool name and the run time.

block_network() refuses every network connection to another computer while the replay runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import dataclasses
import functools
import inspect
import itertools
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Iterator, Sequence

from receptionist.backend import BackendResult, ToolCall
from replay.saved_call import RecordedDelegation, ToolRun

# The delegation ID of the running delegation. ReplayBackendClient sets the value inside the
# task of the delegation. asyncio and asyncio.to_thread() copy the value to each task and thread
# that the delegation task starts, so ToolRecorder reads the delegation ID of each tool run.
CURRENT_DELEGATION: contextvars.ContextVar[str | None] = contextvars.ContextVar("replay_delegation", default=None)

REPLAY_PROVIDER = "replay"
REPLAY_TEXT = "The replay has no reply text. The saved call log does not store the reply text of the backend model."

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}


# ---------------------------------------------------------------- the backend model


@dataclass
class BackendScript:
    """The saved backend responses of one call and the requests that the replay received."""

    delegations: dict[str, RecordedDelegation]
    # The delegation IDs in the order of the session.delegation.created events that the replay sent.
    started: list[str] = field(default_factory=list)
    used: dict[str, int] = field(default_factory=dict)
    extra_requests: dict[str, int] = field(default_factory=dict)
    # The tool names whose arguments the saved log does not have, for each delegation.
    missing_arguments: dict[str, list[str]] = field(default_factory=dict)
    unassigned_requests: int = 0
    # The server time of the next input that the replay has not sent yet. None before the replay starts.
    # math.inf after the last input or before session.closed: every saved response is then released.
    next_input_ms: float | None = None
    _tasks: dict[asyncio.Task, str] = field(default_factory=dict)
    # The tasks that wait in next_response() for the release of a saved response.
    _waiting: set[asyncio.Task] = field(default_factory=set)
    _released: set[asyncio.Task] = field(default_factory=set)
    _changed: asyncio.Event | None = None

    def _event(self) -> asyncio.Event:
        if self._changed is None:
            self._changed = asyncio.Event()
        return self._changed

    def set_next_input(self, server_time_ms: float) -> None:
        """Store the server time of the next input that the replay sends. Wake each waiting response."""
        self.next_input_ms = server_time_ms
        event = self._event()
        event.set()
        event.clear()

    def busy_tasks(self) -> list[asyncio.Task]:
        """Return the delegation tasks that got a saved response and have not reached the next request or the end."""
        return [task for task in self._released if not task.done() and task not in self._waiting]

    def _is_released(self, response_ms: float | None) -> bool:
        if response_ms is None or self.next_input_ms is None:
            return True
        # The saved call got the response before the next input, so the replay has sent every earlier input.
        return self.next_input_ms > response_ms

    async def next_response(self, prompt: str, tools: Any) -> BackendResult:
        """Wait until the replay has sent every input that came before the saved response. Then return next_result()."""
        task = asyncio.current_task()
        delegation_id = self._delegation_for_task()
        recorded = self.delegations.get(delegation_id) if delegation_id is not None else None
        index = self.used.get(delegation_id, 0) if delegation_id is not None else 0
        response_ms = recorded.responses[index].server_time_ms if recorded is not None and index < len(recorded.responses) else None
        if task is not None:
            self._waiting.add(task)
        try:
            while not self._is_released(response_ms):
                await self._event().wait()
        finally:
            if task is not None:
                self._waiting.discard(task)
                self._released.add(task)
        return self.next_result(prompt, tools)

    def delegation_started(self, delegation_id: str) -> None:
        if delegation_id not in self.started:
            self.started.append(delegation_id)

    def _delegation_for_task(self) -> str | None:
        """Return the delegation ID of the current task.

        The name of the delegation task contains the delegation ID in the current delegation runner. When no
        task name contains an ID, the first started delegation without a task gets the task.
        """
        task = asyncio.current_task()
        if task is None:
            return None
        if task in self._tasks:
            return self._tasks[task]
        assigned = set(self._tasks.values())
        free = [delegation_id for delegation_id in self.started if delegation_id not in assigned]
        name = task.get_name()
        chosen = next((delegation_id for delegation_id in free if delegation_id in name), None)
        if chosen is None and free:
            chosen = free[0]
        if chosen is not None:
            self._tasks[task] = chosen
        return chosen

    def next_result(self, prompt: str, tools: Any) -> BackendResult:
        delegation_id = self._delegation_for_task()
        if delegation_id is None:
            self.unassigned_requests += 1
            return _result([], prompt, tools)
        CURRENT_DELEGATION.set(delegation_id)
        recorded = self.delegations.get(delegation_id)
        index = self.used.get(delegation_id, 0)
        if recorded is None or index >= len(recorded.responses):
            self.extra_requests[delegation_id] = self.extra_requests.get(delegation_id, 0) + 1
            return _result([], prompt, tools)
        self.used[delegation_id] = index + 1
        tool_calls = []
        for recorded_call in recorded.responses[index].tool_calls:
            if recorded_call.arguments is None:
                self.missing_arguments.setdefault(delegation_id, []).append(recorded_call.name)
            tool_calls.append(recorded_call)
        return _result(tool_calls, prompt, tools)


_call_numbers = itertools.count(1)


def _result(recorded_calls: Sequence, prompt: str, tools: Any) -> BackendResult:
    tool_calls = tuple(
        ToolCall(call_id=f"replay_call_{next(_call_numbers)}", name=recorded.name, arguments=dict(recorded.arguments or {}))
        for recorded in recorded_calls
    )
    return BackendResult(
        text="" if tool_calls else REPLAY_TEXT,
        tool_calls=tool_calls,
        provider=REPLAY_PROVIDER,
        model=REPLAY_PROVIDER,
        duration_ms=0.0,
        prompt=prompt,
        tools=tools,
    )


# The script of the running replay. replay/runner.py sets the value before the replay and clears the value after.
active_script: BackendScript | None = None


class ReplayBackendClient:
    """A backend model client with the two methods of receptionist.backend.BackendClient.

    create_backend_client() constructs the client with (settings, client=...). The replay changes
    receptionist.backend.PROVIDER_MODULES so that create_backend_client() returns this client.
    """

    provider = REPLAY_PROVIDER

    def __init__(self, settings: Any = None, client: Any = None) -> None:
        if active_script is None:
            raise RuntimeError("ReplayBackendClient exists only during a replay. No replay is running.")
        self.script = active_script

    async def respond(self, prompt: str, conversation: Sequence[Any], tools: Any, last_instruction: str = "") -> BackendResult:
        return await self.script.next_response(prompt, tools)

    async def send_tool_results(self, previous: BackendResult, results: Sequence[Any]) -> BackendResult:
        return await self.script.next_response(previous.prompt, previous.tools)


# ---------------------------------------------------------------- the sideband connection


@dataclass
class SentMessage:
    """One message that a listener sent to GPT-Live, for example "session.commentary.append"."""

    method: str
    arguments: dict[str, Any]
    monotonic_time: float


class _Method:
    def __init__(self, sideband: RecordingSideband, path: tuple[str, ...]) -> None:
        self._sideband = sideband
        self._path = path

    def __getattr__(self, name: str) -> _Method:
        if name.startswith("__"):
            raise AttributeError(name)
        return _Method(self._sideband, self._path + (name,))

    async def __call__(self, *args: Any, **kwargs: Any) -> None:
        arguments = dict(kwargs)
        if args:
            arguments["positional"] = list(args)
        self._sideband.messages.append(SentMessage(".".join(self._path), arguments, time.monotonic()))


class RecordingSideband:
    """Stores every message that a listener sends to GPT-Live. Sends nothing."""

    def __init__(self) -> None:
        self.messages: list[SentMessage] = []

    def __getattr__(self, name: str) -> _Method:
        if name.startswith("__"):
            raise AttributeError(name)
        return _Method(self, (name,))

    def first_result_time(self, delegation_id: str) -> float | None:
        """Return the time of the first session.commentary.append message for the delegation, or None."""
        for message in self.messages:
            if message.method.endswith("commentary.append") and message.arguments.get("delegation_id") == delegation_id:
                return message.monotonic_time
        return None


# ---------------------------------------------------------------- the tools


@dataclass
class RecordedRun:
    delegation_id: str | None
    run: ToolRun


class ToolRecorder:
    """Wraps tool functions. Each wrapped function stores the tool name, the delegation ID and the run time."""

    def __init__(self) -> None:
        self.runs: list[RecordedRun] = []
        self._lock = threading.Lock()

    def _add(self, name: str, start: float) -> None:
        duration_ms = round((time.perf_counter() - start) * 1000.0, 1)
        with self._lock:
            self.runs.append(RecordedRun(CURRENT_DELEGATION.get(), ToolRun(name=name, duration_ms=duration_ms)))

    def wrap(self, tool: Any) -> Any:
        """Return a copy of the Tool record with a wrapped function. A plain function stays plain, so the loader still runs the function in a worker thread."""
        function = tool.function
        name = tool.name
        if inspect.iscoroutinefunction(function):

            @functools.wraps(function)
            async def wrapped(*args: Any, **kwargs: Any) -> Any:
                start = time.perf_counter()
                try:
                    return await function(*args, **kwargs)
                finally:
                    self._add(name, start)

        else:

            @functools.wraps(function)
            def wrapped(*args: Any, **kwargs: Any) -> Any:
                start = time.perf_counter()
                try:
                    return function(*args, **kwargs)
                finally:
                    self._add(name, start)

        return dataclasses.replace(tool, function=wrapped)


# ---------------------------------------------------------------- the network


@contextlib.contextmanager
def block_network() -> Iterator[None]:
    """Refuse every connection and every name lookup for a computer other than this one."""
    real_connect = socket.socket.connect
    real_getaddrinfo = socket.getaddrinfo

    def guarded_connect(sock: socket.socket, address: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else address
        if sock.family in (socket.AF_INET, socket.AF_INET6) and host not in LOCAL_HOSTS:
            raise ConnectionRefusedError(f"Replay network block: connection to {address} refused")
        return real_connect(sock, address)

    def guarded_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None and host not in LOCAL_HOSTS:
            raise socket.gaierror(f"Replay network block: name lookup for {host} refused")
        return real_getaddrinfo(host, *args, **kwargs)

    socket.socket.connect = guarded_connect
    socket.getaddrinfo = guarded_getaddrinfo
    try:
        yield
    finally:
        socket.socket.connect = real_connect
        socket.getaddrinfo = real_getaddrinfo
