"""The replay of one saved call and the comparison with the saved results.

replay_call(path) does these steps:
1. Read the saved call log (replay/saved_call.py).
2. Set the clock of the server code to the start time of the saved call, so date-based tool
   results match the saved call. Reload the sample data of the tool adapter when the module of a
   tool function defines reset().
3. Replace the backend model client, the sideband connection and the network (replay/fakes.py).
4. Load the real listener modules with load_listeners() and create a Call object.
5. Send each saved session event and each saved audio measurement to the listeners, in the saved
   order. The waits between two inputs are the saved waits divided by `speed`, and at most
   `max_gap_seconds`. The replay changes the page time of each audio measurement by the same rule,
   so the measurement times agree with the clock of the replay.
   The replay backend model returns a saved response only after the replay has sent every input
   that the saved call got before the response. Before the replay sends the next input, the replay
   waits until each delegation with a returned response has reached the next backend request or
   the end. Each tool call then comes after the same inputs as in the saved call.
6. Before session.closed, wait until every delegation has a result or `result_timeout_seconds` pass.
7. Compare the tool calls and the tool delays with the saved call. The reply text is not compared.

Tool delay in the replay: the time from the moment the replay sends session.delegation.created to
the first session.commentary.append message with the same delegation ID. The replay backend model
answers when the replay reaches the saved time of the response, and the waits between inputs are
shorter than the saved waits. The replay tool delay is therefore shorter than the saved tool delay.

The replay writes the call log of the replay into a separate folder, never into the folder of saved calls.
"""

from __future__ import annotations

import asyncio
import bisect
import copy
import importlib
import logging
import math
import os
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from receptionist import backend as backend_module
from receptionist import clock
from receptionist import sector as sector_module
from receptionist import settings as settings_module
from receptionist.events import call_listeners
from receptionist.listeners import load_listeners
from receptionist.sideband import Call
from replay import fakes
from replay.saved_call import SavedCall, ToolRun, read_saved_call, without_selection

log = logging.getLogger(__name__)

DEFAULT_SPEED = 10.0
DEFAULT_MAX_GAP_SECONDS = 0.5
DEFAULT_RESULT_TIMEOUT_SECONDS = 10.0
# The longest wait for the delegations with a returned response before the replay sends the next input.
BUSY_TIMEOUT_SECONDS = 2.0

# A replay tool run may take this many milliseconds more than the saved run of the same tool.
TOOL_ALLOWANCE_MS = 100.0
# A replay tool delay may be this many milliseconds longer than the saved tool delay.
DELAY_ALLOWANCE_MS = 250.0

DELEGATION_CREATED = "session.delegation.created"
SESSION_CLOSED = "session.closed"
# The API key value that the replay sets when the environment has no key. No request uses the key.
PLACEHOLDER_KEY = "replay-no-network"


@dataclass
class DelegationReport:
    delegation_id: str
    saved_tools: list[ToolRun]
    replay_tools: list[ToolRun]
    saved_tool_delay_ms: float | None
    replay_tool_delay_ms: float | None
    # The tool names that the replay called with no arguments, because the saved log has no arguments.
    missing_arguments: list[str] = field(default_factory=list)
    # The backend requests of the replay after the last saved response of the delegation.
    extra_backend_requests: int = 0


@dataclass
class ReplayReport:
    path: Path
    delegations: list[DelegationReport]
    # Tool runs outside a delegation, for example the office facts listener at the start of the call.
    other_tool_runs: list[ToolRun]
    sent_messages: list[str]
    problems: list[str]

    def summary(self) -> str:
        """Return a text report: one block for each delegation and the list of problems."""
        lines = [f"Replay of {self.path.name}"]
        for item in self.delegations:
            lines.append(f"  Delegation {item.delegation_id}")
            lines.append(f"    saved tools:  {_tool_text(item.saved_tools)}; tool delay {_ms(item.saved_tool_delay_ms)}")
            lines.append(f"    replay tools: {_tool_text(item.replay_tools)}; tool delay {_ms(item.replay_tool_delay_ms)}")
            if item.missing_arguments:
                lines.append(f"    the saved log has no arguments for: {', '.join(item.missing_arguments)}")
            if item.extra_backend_requests:
                lines.append(f"    backend requests after the last saved response: {item.extra_backend_requests}")
        if self.other_tool_runs:
            lines.append(f"  Tool runs outside a delegation: {_tool_text(self.other_tool_runs)}")
        lines.append(f"  Problems: {len(self.problems)}")
        lines.extend(f"    - {problem}" for problem in self.problems)
        return "\n".join(lines)


def _ms(value: float | None) -> str:
    return "none" if value is None else f"{value:.1f} ms"


def _tool_text(runs: list[ToolRun]) -> str:
    if not runs:
        return "(no tool)"
    return ", ".join(f"{run.name} {_ms(run.duration_ms)}" for run in runs)


# ---------------------------------------------------------------- the comparison


def compare(item: DelegationReport) -> list[str]:
    """Return the differences between the saved tool calls and tool delays and the replay tool calls and tool delays."""
    problems = []
    name = f"Delegation {item.delegation_id}"
    saved_names = sorted(run.name for run in item.saved_tools)
    replay_names = sorted(run.name for run in item.replay_tools)
    if saved_names != replay_names:
        problems.append(f"{name}: the saved call ran the tools {saved_names}. The replay ran the tools {replay_names}.")
    else:
        saved_by_name = sorted(item.saved_tools, key=lambda run: run.name)
        replay_by_name = sorted(item.replay_tools, key=lambda run: run.name)
        for saved, replayed in zip(saved_by_name, replay_by_name):
            if replayed.duration_ms is None:
                problems.append(f"{name}: the replay has no run time for the tool {replayed.name}.")
            elif saved.duration_ms is not None and replayed.duration_ms > saved.duration_ms + TOOL_ALLOWANCE_MS:
                problems.append(
                    f"{name}: the tool {replayed.name} ran for {replayed.duration_ms:.1f} ms in the replay. "
                    f"The saved run took {saved.duration_ms:.1f} ms. The allowance is {TOOL_ALLOWANCE_MS:.0f} ms."
                )
    if item.saved_tool_delay_ms is not None:
        if item.replay_tool_delay_ms is None:
            problems.append(f"{name}: the saved call has a tool delay. The replay sent no result.")
        elif item.replay_tool_delay_ms > item.saved_tool_delay_ms + DELAY_ALLOWANCE_MS:
            problems.append(
                f"{name}: the replay tool delay is {item.replay_tool_delay_ms:.1f} ms. "
                f"The saved tool delay is {item.saved_tool_delay_ms:.1f} ms, and the saved delay includes the backend model time."
            )
    return problems


# ---------------------------------------------------------------- the timing


class _Schedule:
    """Maps a saved server time to a replay time in seconds after the start of the replay."""

    def __init__(self, saved_times: list[float], speed: float, max_gap_seconds: float) -> None:
        if speed <= 0:
            raise ValueError("speed must be greater than 0.")
        self.speed = speed
        self.max_gap = max_gap_seconds
        self.saved = saved_times
        self.offsets = [0.0]
        for before, after in zip(saved_times, saved_times[1:]):
            self.offsets.append(self.offsets[-1] + self._wait(after - before))

    def _wait(self, saved_gap_ms: float) -> float:
        return min(max(saved_gap_ms, 0.0) / 1000.0 / self.speed, self.max_gap)

    def offset(self, saved_ms: float) -> float:
        index = bisect.bisect_right(self.saved, saved_ms)
        if index == 0:
            return self.offsets[0] - self._wait(self.saved[0] - saved_ms)
        if index == len(self.saved):
            return self.offsets[-1] + self._wait(saved_ms - self.saved[-1])
        low, high = self.saved[index - 1], self.saved[index]
        if high == low:
            return self.offsets[index - 1]
        share = (saved_ms - low) / (high - low)
        return self.offsets[index - 1] + share * (self.offsets[index] - self.offsets[index - 1])


# ---------------------------------------------------------------- the changes to the environment


class _Changes:
    """Changes attributes and environment variables, and restores every old value at the end."""

    _MISSING = object()

    def __init__(self) -> None:
        self._undo: list[Any] = []

    def set_attribute(self, target: Any, name: str, value: Any) -> None:
        old = getattr(target, name, self._MISSING)
        self._undo.append((target, name, old))
        setattr(target, name, value)

    def set_item(self, mapping: Any, key: Any, value: Any) -> None:
        old = mapping.get(key, self._MISSING)
        self._undo.append((mapping, key, old, "item"))
        mapping[key] = value

    def restore(self) -> None:
        for entry in reversed(self._undo):
            if len(entry) == 4:
                mapping, key, old, _ = entry
                if old is self._MISSING:
                    mapping.pop(key, None)
                else:
                    mapping[key] = old
            else:
                target, name, old = entry
                if old is self._MISSING:
                    delattr(target, name)
                else:
                    setattr(target, name, old)
        self._undo.clear()


def _reset_tool_data(tools: list[Any]) -> None:
    """Call reset() of each module that defines a tool function and a reset() function, once per module."""
    done = set()
    for tool in tools:
        module = sys.modules.get(getattr(tool.function, "__module__", ""))
        if module is None or module in done:
            continue
        done.add(module)
        reset = getattr(module, "reset", None)
        if callable(reset):
            reset()


# ---------------------------------------------------------------- the replay


async def replay_call(
    path: str | Path,
    *,
    speed: float = DEFAULT_SPEED,
    max_gap_seconds: float = DEFAULT_MAX_GAP_SECONDS,
    result_timeout_seconds: float = DEFAULT_RESULT_TIMEOUT_SECONDS,
    log_folder: str | Path | None = None,
) -> ReplayReport:
    """Replay one saved call with the server code and return the report. The replay opens no network connection."""
    saved = read_saved_call(path)
    if log_folder is None:
        log_folder = tempfile.mkdtemp(prefix="replay_logs_")
    changes = _Changes()
    script = fakes.BackendScript(delegations=without_selection(saved.delegations))
    recorder = fakes.ToolRecorder()
    listener_modules = {name: module for name, module in sys.modules.items() if name.startswith("receptionist.listeners.")}
    try:
        changes.set_item(os.environ, "RECEPTIONIST_LOG_FOLDER", str(log_folder))
        if not os.environ.get("OPENAI_API_KEY"):
            changes.set_item(os.environ, "OPENAI_API_KEY", PLACEHOLDER_KEY)
        settings_module.get_settings.cache_clear()
        settings_module.get_settings()

        start_time = datetime.fromtimestamp(saved.start_ms / 1000.0)
        changes.set_attribute(clock, "now", lambda: start_time)

        for provider in list(backend_module.PROVIDER_MODULES):
            changes.set_item(backend_module.PROVIDER_MODULES, provider, ("replay.fakes", "ReplayBackendClient"))
        changes.set_attribute(fakes, "active_script", script)

        # The replay uses the sector of the saved call, so a saved dental call replays with the dental tools
        # when SECTOR in .env names another sector.
        sector = sector_module.load_sector_at_start(saved.sector)
        changes.set_attribute(sector_module, "current_sector", lambda: sector)
        adapter = importlib.import_module(sector.tool_adapter)
        original_get_tools = adapter.get_tools
        _reset_tool_data(list(original_get_tools()))
        changes.set_attribute(adapter, "get_tools", lambda: [recorder.wrap(tool) for tool in original_get_tools()])

        with fakes.block_network():
            sideband, created_at = await _run(saved, script, speed, max_gap_seconds, result_timeout_seconds)

        _reset_tool_data(list(original_get_tools()))
    finally:
        changes.restore()
        settings_module.get_settings.cache_clear()
        for name in [name for name in sys.modules if name.startswith("receptionist.listeners.")]:
            if name in listener_modules:
                sys.modules[name] = listener_modules[name]
            else:
                del sys.modules[name]

    return _report(saved, script, recorder, sideband, created_at)


async def _run(
    saved: SavedCall, script: fakes.BackendScript, speed: float, max_gap_seconds: float, result_timeout_seconds: float
) -> tuple[fakes.RecordingSideband, dict[str, float]]:
    listeners = load_listeners()
    call = Call(f"replay_{saved.session_id}", listeners)
    sideband = fakes.RecordingSideband()
    call.sideband = sideband
    call.sideband_opened_at = time.monotonic()
    call.sideband_ready.set()

    async def end_call() -> None:
        await sideband.session.close()

    call.end_call = end_call
    tasks_before = asyncio.all_tasks()
    created_at: dict[str, float] = {}

    async def wait_until_released_work_stops() -> None:
        # Each delegation task with a returned response runs the tool calls before the next input.
        deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
        await asyncio.sleep(0)
        while script.busy_tasks() and time.monotonic() < deadline:
            await asyncio.sleep(0.005)

    async def release(next_input_ms: float) -> None:
        script.set_next_input(next_input_ms)
        await wait_until_released_work_stops()

    async def wait_for_results() -> None:
        deadline = time.monotonic() + result_timeout_seconds
        while time.monotonic() < deadline:
            if all(sideband.first_result_time(delegation_id) is not None for delegation_id in created_at):
                return
            await asyncio.sleep(0.02)

    await call_listeners(listeners, "on_call_start", call)
    schedule = _Schedule([item.server_time_ms for item in saved.inputs], speed, max_gap_seconds)
    start = time.monotonic()
    start_epoch_ms = time.time() * 1000.0
    closed = False
    for index, item in enumerate(saved.inputs):
        wait = start + schedule.offsets[index] - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        payload = copy.deepcopy(item.payload)
        # session.closed comes after every saved response, so every saved response is released before the wait for results.
        await release(math.inf if payload.get("type") == SESSION_CLOSED else item.server_time_ms)
        if item.record == "audio_measurement":
            if isinstance(payload.get("time_ms"), (int, float)):
                payload["time_ms"] = round(start_epoch_ms + schedule.offset(float(payload["time_ms"])) * 1000.0, 1)
            await call_listeners(listeners, "on_audio_measurement", call, payload)
            continue
        kind = payload.get("type")
        if kind == DELEGATION_CREATED:
            delegation_id = (payload.get("delegation") or {}).get("id")
            if isinstance(delegation_id, str) and delegation_id not in created_at:
                created_at[delegation_id] = time.monotonic()
                script.delegation_started(delegation_id)
        if kind == SESSION_CLOSED:
            await wait_for_results()
            closed = True
        await call_listeners(listeners, "on_session_event", call, payload)
        if closed:
            break
    if not closed:
        await release(math.inf)
        await wait_for_results()
    call.sideband = None
    await call.finish()

    leftover = [task for task in asyncio.all_tasks() - tasks_before if not task.done() and task is not asyncio.current_task()]
    for task in leftover:
        task.cancel()
    if leftover:
        await asyncio.gather(*leftover, return_exceptions=True)
    return sideband, created_at


def _report(
    saved: SavedCall,
    script: fakes.BackendScript,
    recorder: fakes.ToolRecorder,
    sideband: fakes.RecordingSideband,
    created_at: dict[str, float],
) -> ReplayReport:
    items = []
    for delegation_id, recorded in saved.delegations.items():
        result_time = sideband.first_result_time(delegation_id)
        replay_delay = None
        if result_time is not None and delegation_id in created_at:
            replay_delay = round((result_time - created_at[delegation_id]) * 1000.0, 1)
        items.append(
            DelegationReport(
                delegation_id=delegation_id,
                saved_tools=list(recorded.tool_runs),
                replay_tools=[entry.run for entry in recorder.runs if entry.delegation_id == delegation_id],
                saved_tool_delay_ms=recorded.tool_delay_ms,
                replay_tool_delay_ms=replay_delay,
                missing_arguments=list(script.missing_arguments.get(delegation_id, [])),
                extra_backend_requests=script.extra_requests.get(delegation_id, 0),
            )
        )
    problems = [problem for item in items for problem in compare(item)]
    known = set(saved.delegations)
    for entry in recorder.runs:
        if entry.delegation_id is not None and entry.delegation_id not in known:
            problems.append(f"The replay ran the tool {entry.run.name} for the unknown delegation {entry.delegation_id}.")
    if script.unassigned_requests:
        problems.append(f"The replay received {script.unassigned_requests} backend requests outside a delegation.")
    counts = Counter(message.method for message in sideband.messages)
    return ReplayReport(
        path=saved.path,
        delegations=items,
        other_tool_runs=[entry.run for entry in recorder.runs if entry.delegation_id is None],
        sent_messages=[f"{method} x{count}" for method, count in sorted(counts.items())],
        problems=problems,
    )


def run_replay(path: str | Path, **options: Any) -> ReplayReport:
    """Run replay_call() in a new event loop. Use replay_call() inside a running event loop."""
    return asyncio.run(replay_call(path, **options))
