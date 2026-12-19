"""Tests for receptionist/listeners/delegation.py.

FakeBackend replaces the backend model client. FakeBackend returns scripted responses and
records each request. FakeConnection replaces the sideband connection and records each
message to GPT-Live. The block_network fixture refuses every network connection to a
computer other than this one, so no test can send a request to OpenAI or to Amazon Bedrock.

The dental sector tools run for real. The fresh_dental_data fixture reloads the
dental sample data before each test and after each test.
"""

import asyncio
import dataclasses
import importlib
import itertools
import json
import socket
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from sectors.dental import tools as dental_tools
from receptionist import clock
from receptionist import sector as sector_module
from receptionist import workflows as workflows_module
from receptionist.backend import BackendResult, ToolCall
from receptionist.events import call_listeners, speech_edge
from receptionist.listeners import load_listeners
from receptionist.pending_writes import CONFIRMATION_REQUIRED, CONFIRMATION_STILL_REQUIRED
from receptionist.server import create_app
from receptionist.settings import Settings
from receptionist.sideband import Call
from receptionist.tools import READ, WRITE, Tool, ToolSet
from receptionist.tools.slots import build_slots
from receptionist.workflows import Workflow, WorkflowSet

delegation = importlib.import_module("receptionist.listeners.delegation")
transcript_listener = importlib.import_module("receptionist.listeners.transcript")
delays = importlib.import_module("receptionist.listeners.delays")
call_log = importlib.import_module("receptionist.listeners.call_log")

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
DATA_FOLDER = Path(dental_tools.DATA_FOLDER)
SELECT = delegation.SELECTION_TOOL_NAME
# The delegation ID of the example event in the OpenAI Delegation guide (docs/api_notes.md, question 3).
DOCUMENTED_ID = "item_9tA2bF3h7K9m2P5q8R1s4"
# 2026-12-14 is a Monday. The fixture sets the clock to this time before the dental tools load the sample data.
NOW = datetime(2026, 12, 14, 7, 0)


# ---------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    """Refuse every connection and every name lookup for a computer other than this one."""
    real_connect = socket.socket.connect
    real_getaddrinfo = socket.getaddrinfo

    def guarded_connect(sock, address):
        host = address[0] if isinstance(address, tuple) else address
        if sock.family in (socket.AF_INET, socket.AF_INET6) and host not in LOCAL_HOSTS:
            raise ConnectionRefusedError(f"Test network block: connection to {address} refused")
        return real_connect(sock, address)

    def guarded_getaddrinfo(host, *args, **kwargs):
        if host is not None and host not in LOCAL_HOSTS:
            raise socket.gaierror(f"Test network block: name lookup for {host} refused")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)


@pytest.fixture(autouse=True)
def fresh_dental_data(monkeypatch):
    """Set the clock to NOW. Reload the dental sample data before each test and after each test."""
    monkeypatch.setattr(clock, "now", lambda: NOW)
    dental_tools.STORE.reset()
    yield
    dental_tools.STORE.reset()


@pytest.fixture(autouse=True)
def short_transcript_wait(monkeypatch):
    monkeypatch.setattr(delegation, "TRANSCRIPT_WAIT_SECONDS", 0.05)


@pytest.fixture(autouse=True)
def log_folder(tmp_path, monkeypatch):
    folder = tmp_path / "logs"
    monkeypatch.setattr(call_log, "LOG_FOLDER", folder)
    return folder


@pytest.fixture
def backend(monkeypatch):
    fake = FakeBackend()
    monkeypatch.setattr(delegation, "backend_client", fake)
    return fake


# ---------------------------------------------------------------- sample data


def load_data(file_name):
    return json.loads((DATA_FOLDER / file_name).read_text(encoding="utf-8"))


def open_slot_ids():
    taken = {appointment["slot_id"] for appointment in load_data("appointments.json")}
    slots = build_slots(load_data("slots.json"), load_data("office.json")["hours"], NOW)
    return [slot["slot_id"] for slot in slots if slot["slot_id"] not in taken]


PATIENT = load_data("patients.json")[0]
PATIENT_NAME = f"{PATIENT['first_name']} {PATIENT['last_name']}"
IDENTITY = {"name": PATIENT_NAME, "date_of_birth": PATIENT["date_of_birth"]}
FIRST_SLOT, SECOND_SLOT = open_slot_ids()[:2]
BOOKING = {"patient_id": PATIENT["patient_id"], "slot_id": FIRST_SLOT, "reason": "Cleaning"}


def slot_is_open(slot_id):
    return slot_id in [slot["slot_id"] for slot in dental_tools.STORE.list_open_slots()["slots"]]


# ---------------------------------------------------------------- fakes


_call_ids = itertools.count(1)


class Block:
    """A FakeBackend step that waits for an asyncio event before the next step."""

    def __init__(self):
        self.event = asyncio.Event()


def select(name):
    return ("calls", [(SELECT, {"workflow": name})])


def calls(*pairs):
    return ("calls", list(pairs))


def say(text):
    return ("text", text)


def calls_with_text(text, *pairs):
    """A response with tool calls and reply text together."""
    return ("both", (list(pairs), text))


def fail(message):
    return ("error", message)


class FakeBackend:
    """Replaces the backend model client. Returns the scripted steps in order and records each request."""

    provider = "fake"

    def __init__(self, steps=()):
        self.steps = list(steps)
        self.requests = []
        # The tool name of each tool call ID that FakeBackend returned.
        self.call_names = {}

    def add(self, *steps):
        self.steps.extend(steps)

    async def respond(self, prompt, conversation, tools):
        self.requests.append({"kind": "respond", "prompt": prompt, "conversation": list(conversation), "tools": tools.names()})
        return await self._next(prompt, tools)

    async def send_tool_results(self, previous, results):
        self.requests.append({"kind": "results", "prompt": previous.prompt, "tools": previous.tools.names(), "results": list(results)})
        return await self._next(previous.prompt, previous.tools)

    async def _next(self, prompt, tools):
        step = self.steps.pop(0)
        while isinstance(step, Block):
            await step.event.wait()
            step = self.steps.pop(0)
        kind, value = step
        if kind == "error":
            raise RuntimeError(value)
        if kind == "text":
            tool_calls = ()
            text = value
        elif kind == "both":
            value, text = value
            tool_calls = tuple(ToolCall(call_id=f"call_{next(_call_ids)}", name=name, arguments=dict(arguments)) for name, arguments in value)
        else:
            tool_calls = tuple(ToolCall(call_id=f"call_{next(_call_ids)}", name=name, arguments=dict(arguments)) for name, arguments in value)
            text = ""
        for tool_call in tool_calls:
            self.call_names[tool_call.call_id] = tool_call.name
        return BackendResult(text=text, tool_calls=tool_calls, provider="fake", model="fake-model", duration_ms=1.0, prompt=prompt, tools=tools)

    def results_of(self, tool_name):
        """Return the output of every tool result for tool_name, in request order."""
        return [
            result.output
            for request in self.requests
            if request["kind"] == "results"
            for result in request["results"]
            if self.call_names.get(result.call_id) == tool_name
        ]


class FakeConnection:
    """Replaces the sideband connection. Records each message that a listener sends to GPT-Live."""

    def __init__(self):
        self.sent = []
        self.session = SimpleNamespace(
            commentary=SimpleNamespace(append=self._commentary),
            instructions=SimpleNamespace(append=self._instructions),
            close=self._close,
        )

    async def _commentary(self, *, content, delegation_id, event_id=None):
        self.sent.append({"type": "session.commentary.append", "content": content, "delegation_id": delegation_id, "event_id": event_id})

    async def _instructions(self, *, content, delegation_id, event_id=None):
        self.sent.append({"type": "session.instructions.append", "content": content, "delegation_id": delegation_id, "event_id": event_id})

    async def _close(self, event_id=None):
        pass

    def results_for(self, delegation_id):
        return [message for message in self.sent if message["type"] == "session.commentary.append" and message["delegation_id"] == delegation_id]


def make_call(session_id="live_test_1", listeners=()):
    call = Call(session_id, list(listeners))
    call.sideband = FakeConnection()
    return call


_event_ids = itertools.count(1)


def caller(text):
    return {"type": "session.input_transcript.delta", "event_id": f"event_{next(_event_ids)}", "delta": text, "start_ms": 0, "end_ms": 0}


def receptionist(text):
    return {"type": "session.output_transcript.delta", "event_id": f"event_{next(_event_ids)}", "delta": text, "start_ms": 0, "end_ms": 0}


def delegation_created(delegation_id, offset_ms=1000):
    """A session.delegation.created event in the shape of the OpenAI Delegation guide."""
    return {
        "type": "session.delegation.created",
        "event_id": f"event_{next(_event_ids)}",
        "offset_ms": offset_ms,
        "delegation": {"id": delegation_id, "type": "delegation", "target": "client"},
    }


async def start(call):
    for listener in (call_log, delays, delegation, transcript_listener):
        await listener.on_call_start(call)


async def feed(call, *session_events):
    """Pass each event to the listeners in the order of the server: call_log, delays, delegation, transcript."""
    for event in session_events:
        for listener in (call_log, delays, delegation, transcript_listener):
            await listener.on_session_event(call, event)


async def settle(call):
    """Wait until every running delegation of the call has finished."""
    for _ in range(100):
        tasks = delegation.running_tasks(call)
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)
    raise AssertionError("the delegations did not finish")


async def wait_until(condition, timeout=3.0):
    for _ in range(int(timeout / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the condition did not become true in time")


def read_records(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


READING = f"{PATIENT['first_name']}, the first open time, for a cleaning. Shall I book the visit?"


async def first_booking_request(call, backend, delegation_id="item_1"):
    """The caller asks for a booking. The backend model requests the booking at once. The listener stores the write."""
    backend.add(
        select("book_appointment"),
        calls(("find_patient", IDENTITY), ("list_open_slots", {})),
        calls(("book_appointment", BOOKING)),
        say(READING),
    )
    await feed(call, receptionist("Hello, how can I help?"), caller(f"Hi, this is {PATIENT_NAME}. Book a cleaning at the first open time."))
    await feed(call, delegation_created(delegation_id))
    await settle(call)


async def read_and_hear_yes(call):
    await feed(call, receptionist(READING), caller("Yes, please."))


# ---------------------------------------------------------------- the confirmation check


async def test_a_write_tool_does_not_run_at_the_first_request(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)

    assert slot_is_open(FIRST_SLOT)
    stored = backend.results_of("book_appointment")
    assert len(stored) == 1 and stored[0]["error_code"] == CONFIRMATION_REQUIRED
    assert delegation.pending_write(call).tool_name == "book_appointment"
    assert delegation.pending_write(call).arguments == BOOKING
    # The receptionist gets the reading of the details as the delegation result.
    assert [message["content"] for message in call.sideband.results_for("item_1")] == [READING]


NEW_PATIENT = {"first_name": "Ana", "last_name": "Testcaller", "date_of_birth": "1990-05-17", "phone": "555-0199"}
NEW_PATIENT_READING = "Ana Testcaller, born May seventeenth, nineteen ninety, phone 555-0199. Is that right?"


async def test_create_patient_does_not_run_at_the_first_request_and_runs_after_a_yes(backend):
    call = make_call()
    await start(call)
    backend.add(
        select("book_appointment"),
        calls(("create_patient", NEW_PATIENT)),
        say(NEW_PATIENT_READING),
    )
    await feed(call, receptionist("Hello, how can I help?"), caller("I'm a new patient, Ana Testcaller. Book a cleaning."))
    await feed(call, delegation_created("item_1"))
    await settle(call)

    stored = backend.results_of("create_patient")
    assert len(stored) == 1 and stored[0]["error_code"] == CONFIRMATION_REQUIRED
    assert dental_tools.STORE.find_patient("Ana Testcaller", NEW_PATIENT["date_of_birth"])["error_code"] == "unknown_patient"
    assert delegation.pending_write(call).tool_name == "create_patient"

    await feed(call, receptionist(NEW_PATIENT_READING), caller("Yes, that's right."))
    backend.add(calls(("create_patient", NEW_PATIENT)), say("Thanks, Ana. What day suits you?"))
    await feed(call, delegation_created("item_2"))
    await settle(call)

    created = backend.results_of("create_patient")[-1]
    assert created["ok"] is True
    found = dental_tools.STORE.find_patient("Ana Testcaller", NEW_PATIENT["date_of_birth"])
    assert [match["patient_id"] for match in found["patients"]] == [created["patient"]["patient_id"]]
    assert delegation.pending_write(call) is None


async def test_a_repeated_identical_request_after_new_caller_speech_runs_the_write(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    await read_and_hear_yes(call)
    backend.add(calls(("book_appointment", BOOKING)), say("You're booked."))
    await feed(call, delegation_created("item_2"))
    await settle(call)

    assert not slot_is_open(FIRST_SLOT)
    booked = backend.results_of("book_appointment")[-1]
    assert booked["ok"] is True and booked["appointment"]["slot_id"] == FIRST_SLOT
    assert delegation.pending_write(call) is None
    # The prompt of the second delegation names the stored write, so the backend model can repeat the request at once.
    second_prompt = backend.requests[-2]["prompt"]
    assert "book_appointment" in second_prompt and FIRST_SLOT in second_prompt


async def test_a_repeated_request_without_new_caller_speech_does_not_run_the_write(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    # The receptionist reads the details. The caller says nothing. GPT-Live delegates again.
    await feed(call, receptionist(READING))
    backend.add(calls(("book_appointment", BOOKING)), say("Shall I book the visit?"))
    await feed(call, delegation_created("item_2"))
    await settle(call)

    assert slot_is_open(FIRST_SLOT)
    assert backend.results_of("book_appointment")[-1]["error_code"] == CONFIRMATION_STILL_REQUIRED
    assert delegation.pending_write(call).delegation_id == "item_1"


async def test_a_second_request_in_the_same_delegation_does_not_run_the_write(backend):
    """The backend model requests the same write twice in one delegation. No caller speech comes between the two requests."""
    call = make_call()
    await start(call)
    backend.add(
        select("book_appointment"),
        calls(("find_patient", IDENTITY)),
        calls(("book_appointment", BOOKING)),
        calls(("book_appointment", BOOKING)),
        say(READING),
    )
    await feed(call, caller(f"Book {PATIENT_NAME} at the first open time."), delegation_created("item_1"))
    await settle(call)

    assert slot_is_open(FIRST_SLOT)
    assert [result["error_code"] for result in backend.results_of("book_appointment")] == [CONFIRMATION_REQUIRED, CONFIRMATION_STILL_REQUIRED]


async def test_changed_details_discard_the_stored_write(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    changed = {**BOOKING, "slot_id": SECOND_SLOT}
    await feed(call, receptionist(READING), caller("No, make the visit the second open time."))
    backend.add(calls(("book_appointment", changed)), say("The second open time, for a cleaning. Shall I book the visit?"))
    await feed(call, delegation_created("item_2"))
    await settle(call)

    # Neither booking ran. The new details replace the stored write and need a new reading and a new yes.
    assert slot_is_open(FIRST_SLOT) and slot_is_open(SECOND_SLOT)
    assert backend.results_of("book_appointment")[-1]["error_code"] == CONFIRMATION_REQUIRED
    assert delegation.pending_write(call).arguments == changed

    # A yes to the old details does not run the old booking.
    await feed(call, receptionist("Shall I book the visit?"), caller("Yes."))
    backend.add(calls(("book_appointment", BOOKING)), say("Shall I book the first open time?"))
    await feed(call, delegation_created("item_3"))
    await settle(call)
    assert slot_is_open(FIRST_SLOT)

    records = read_records(call_log.log_path(call))
    discarded = [record for record in records if record["record"] == "delegation_write" and record["action"] == "discarded"]
    assert [record["arguments"]["slot_id"] for record in discarded] == [FIRST_SLOT, SECOND_SLOT]


async def test_a_changed_request_discards_the_stored_write_and_cancels_running_backend_work(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)

    # Delegation item_2 waits in the backend model. The caller then changes the request.
    blocked = Block()
    backend.add(blocked)
    await feed(call, receptionist(READING), caller("Hmm, wait."), delegation_created("item_2"))
    await wait_until(lambda: len(backend.requests) == 5)
    [running] = delegation.running_tasks(call)

    backend.add(select("office_questions"), calls(("get_office_info", {"topic": "hours"})))
    await feed(call, caller(" Actually, forget the booking. When are you open?"), delegation_created("item_3"))
    await settle(call)

    assert running.cancelled()
    assert delegation.pending_write(call) is None
    assert delegation.current_workflow(call) == "office_questions"
    assert call.sideband.results_for("item_2") == []
    # office_questions only reads data, so the runner sends the tool result without a second backend request.
    [result] = [message["content"] for message in call.sideband.results_for("item_3")]
    assert result.startswith(delegation.DIRECT_RESULT_INTRO + " Result of get_office_info: ")
    # After the change, the backend model gets only the tools of the new workflow. One delegation changes the workflow once.
    assert backend.requests[-1]["tools"] == ["get_office_info", "list_open_slots"]
    assert slot_is_open(FIRST_SLOT)
    records = read_records(call_log.log_path(call))
    assert [record["delegation_id"] for record in records if record["record"] == "delegation_cancelled"] == ["item_2"]


# ---------------------------------------------------------------- workflow selection and the backend request


async def test_the_first_request_gets_the_tools_of_every_workflow(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)

    first, first_workflow_request = backend.requests[0], backend.requests[1]
    every_tool = {name for selected in delegation.workflow_set for name in selected.tools.names()}
    assert set(first["tools"]) == every_tool | {SELECT}
    assert first["tools"][-1] == SELECT
    for name in delegation.workflow_set.names():
        assert name in first["prompt"]
    # The response had only choose_workflow, so the next request gets only the tools of the chosen workflow.
    booking = delegation.workflow_set.select("book_appointment")
    assert first_workflow_request["tools"] == [*booking.tools.names(), SELECT]
    assert first_workflow_request["prompt"].startswith(booking.prompt)
    assert delegation.current_workflow(call) == "book_appointment"


async def test_a_later_delegation_skips_the_selection_step(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    count = len(backend.requests)
    await read_and_hear_yes(call)
    backend.add(calls(("book_appointment", BOOKING)), say("You're booked."))
    await feed(call, delegation_created("item_2"))
    await settle(call)

    assert backend.requests[count]["kind"] == "respond"
    assert SELECT in backend.requests[count]["tools"] and len(backend.requests[count]["tools"]) > 1


async def test_the_backend_request_holds_the_stored_transcript(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)

    conversation = backend.requests[0]["conversation"]
    # The greeting comes before any caller speech. The conversation starts with the caller.
    assert [(message.role, message.text) for message in conversation] == [
        ("user", f"Hi, this is {PATIENT_NAME}. Book a cleaning at the first open time."),
    ]


async def test_a_request_outside_the_workflows_gets_the_reply_of_the_selection_step(backend):
    call = make_call()
    await start(call)
    reply = "I can't order a taxi for you, but I can give the staff a message."
    backend.add(say(reply))
    await feed(call, caller("Can you order me a taxi?"), delegation_created("item_1"))
    await settle(call)

    assert [message["content"] for message in call.sideband.results_for("item_1")] == [reply]
    assert delegation.current_workflow(call) is None
    assert len(backend.requests) == 1


async def test_the_first_request_can_choose_the_workflow_and_call_a_tool_in_one_response(backend):
    """One backend request: choose_workflow and list_open_slots together. office_questions only reads data."""
    backend.add(calls((SELECT, {"workflow": "office_questions"}), ("list_open_slots", {"date": "2026-12-15"})))
    call = make_call()
    await start(call)
    await feed(call, caller("Is Tuesday, December fifteenth at eight thirty free?"), delegation_created("item_1"))
    await settle(call)

    assert len(backend.requests) == 1
    assert delegation.current_workflow(call) == "office_questions"
    [result] = [message["content"] for message in call.sideband.results_for("item_1")]
    assert "Result of list_open_slots" in result


async def test_a_tool_outside_the_chosen_workflow_is_not_run(backend):
    """The first response chooses office_questions but calls find_patient. The runner returns an error and asks again."""
    backend.add(
        calls((SELECT, {"workflow": "office_questions"}), ("find_patient", IDENTITY)),
        say("Which day would you like?"),
    )
    call = make_call()
    await start(call)
    await feed(call, caller("Is anything free?"), delegation_created("item_1"))
    await settle(call)

    [output] = backend.results_of("find_patient")
    assert output["error_code"] == "unknown_tool"
    follow_up = backend.requests[1]
    office = delegation.workflow_set.select("office_questions")
    assert follow_up["prompt"].startswith(office.prompt)
    # The follow-up keeps the description of find_patient, because the messages hold the find_patient call.
    assert follow_up["tools"] == [*office.tools.names(), SELECT, "find_patient"]
    assert [message["content"] for message in call.sideband.results_for("item_1")] == ["Which day would you like?"]


async def test_tool_calls_without_choose_workflow_use_the_one_workflow_that_has_the_tools(backend):
    backend.add(calls(("get_office_info", {"topic": "hours"})))
    call = make_call()
    await start(call)
    await feed(call, caller("When are you open?"), delegation_created("item_1"))
    await settle(call)

    assert delegation.current_workflow(call) == "office_questions"
    assert len(backend.requests) == 1


async def test_tool_calls_of_several_workflows_without_choose_workflow_use_the_selection_request(backend):
    """list_open_slots is in three workflows, so the runner asks the older selection request."""
    backend.add(
        calls(("list_open_slots", {"date": "2026-12-15"})),
        select("office_questions"),
        calls(("list_open_slots", {"date": "2026-12-15"})),
    )
    call = make_call()
    await start(call)
    await feed(call, caller("Is Tuesday, December fifteenth free?"), delegation_created("item_1"))
    await settle(call)

    assert backend.requests[1]["tools"] == [SELECT]
    assert delegation.current_workflow(call) == "office_questions"
    assert len(backend.requests) == 3


# ---------------------------------------------------------------- tool calls at the same time


def lookup_workflows(tools):
    tool_set = ToolSet(tools)
    workflow = Workflow(name="lookups", prompt="Look up the facts.", tool_names=tuple(tool_set.names()), source=Path("lookups.toml"))
    return WorkflowSet([workflow], tool_set)


def empty_schema():
    return {"type": "object", "properties": {}}


async def test_several_async_tool_calls_in_one_response_run_at_the_same_time(backend, monkeypatch):
    times = []

    def slow_tool(name):
        async def function():
            times.append(("start", name, time.perf_counter()))
            await asyncio.sleep(0.2)
            times.append(("end", name, time.perf_counter()))
            return {"ok": True, "tool": name}

        return Tool(name=name, description=f"A slow tool named {name}.", parameters=empty_schema(), access=READ, function=function)

    monkeypatch.setattr(delegation, "workflow_set", lookup_workflows([slow_tool("hours"), slow_tool("slots"), slow_tool("prices")]))
    backend.add(select("lookups"), calls(("hours", {}), ("slots", {}), ("prices", {})), say("Done."))
    call = make_call()
    await start(call)
    await feed(call, caller("Tell me everything."), delegation_created("item_1"))
    await settle(call)

    kinds = [kind for kind, _, _ in times]
    # Every tool started before any tool ended.
    assert kinds == ["start"] * 3 + ["end"] * 3
    first_start = min(moment for kind, _, moment in times if kind == "start")
    last_end = max(moment for kind, _, moment in times if kind == "end")
    assert last_end - first_start < 0.35


async def test_several_plain_tool_calls_in_one_response_run_at_the_same_time(backend, monkeypatch):
    """Each plain tool function waits at a barrier for both tool functions. Run one after the other, the barrier fails."""
    barrier = threading.Barrier(2, timeout=2)

    def waiting_tool(name):
        def function():
            barrier.wait()
            return {"ok": True, "tool": name}

        return Tool(name=name, description=f"A tool named {name}.", parameters=empty_schema(), access=READ, function=function)

    monkeypatch.setattr(delegation, "workflow_set", lookup_workflows([waiting_tool("first"), waiting_tool("second")]))
    backend.add(select("lookups"), calls(("first", {}), ("second", {})))
    call = make_call()
    await start(call)
    await feed(call, caller("Look up both."), delegation_created("item_1"))
    await settle(call)

    # Both tools only read data, so the runner sends both results without a second backend request.
    assert len(backend.requests) == 2
    [result] = [message["content"] for message in call.sideband.results_for("item_1")]
    assert result == " ".join([
        delegation.DIRECT_RESULT_INTRO,
        'Result of first: {"tool": "first"}',
        'Result of second: {"tool": "second"}',
    ])


async def test_two_write_calls_in_one_response_store_only_the_first(backend, monkeypatch):
    ran = []

    def write_tool(name):
        return Tool(name=name, description=f"A write tool named {name}.", parameters=empty_schema(), access=WRITE, function=lambda: ran.append(name))

    monkeypatch.setattr(delegation, "workflow_set", lookup_workflows([write_tool("first_write"), write_tool("second_write")]))
    backend.add(select("lookups"), calls(("first_write", {}), ("second_write", {})), say("Shall I go ahead?"))
    call = make_call()
    await start(call)
    await feed(call, caller("Do both."), delegation_created("item_1"))
    await settle(call)

    assert ran == []
    assert delegation.pending_write(call).tool_name == "first_write"
    codes = [result.output["error_code"] for result in backend.requests[2]["results"]]
    assert codes == [CONFIRMATION_REQUIRED, "one_write_at_a_time"]


# ---------------------------------------------------------------- the result for GPT-Live


async def test_the_result_is_sent_with_the_original_delegation_id(backend):
    call = make_call()
    await start(call)
    backend.add(say("I can give the staff a message."))
    await feed(call, caller("Can you fax my records?"), delegation_created(DOCUMENTED_ID))
    await settle(call)

    [message] = call.sideband.sent
    assert message["type"] == "session.commentary.append"
    assert message["delegation_id"] == DOCUMENTED_ID
    assert message["content"] == "I can give the staff a message."
    assert message["event_id"]


async def test_tool_result_sent_is_called_after_the_result_is_sent(backend, monkeypatch):
    call = make_call()
    seen = []
    real = delays.tool_result_sent

    async def spy(spied_call, delegation_id):
        seen.append((delegation_id, len(spied_call.sideband.sent)))
        return await real(spied_call, delegation_id)

    monkeypatch.setattr(delays, "tool_result_sent", spy)
    await start(call)
    backend.add(say("I can give the staff a message."))
    await feed(call, caller("Can you fax my records?"), delegation_created("item_1"))
    await settle(call)

    assert seen == [("item_1", 1)]
    records = read_records(call_log.log_path(call))
    [tool_delay] = [record for record in records if record["record"] == "tool_delay"]
    assert tool_delay["delegation_id"] == "item_1" and tool_delay["tool_delay_ms"] >= 0


async def test_a_backend_error_still_sends_a_result_and_records_the_tool_delay(backend):
    call = make_call()
    await start(call)
    backend.add(fail("the provider is down"))
    await feed(call, caller("When are you open?"), delegation_created("item_1"))
    await settle(call)

    [message] = call.sideband.results_for("item_1")
    assert "staff" in message["content"]
    records = read_records(call_log.log_path(call))
    assert [record["delegation_id"] for record in records if record["record"] == "tool_delay"] == ["item_1"]
    assert [record["delegation_id"] for record in records if record["record"] == "delegation_error"] == ["item_1"]


def test_a_long_result_is_split_into_parts_under_the_append_limit():
    sentence = "The office has a long list of facts for the caller today. "
    text = (sentence * 80).strip()
    parts = delegation.split_content(text)
    assert len(parts) > 1
    assert all(len(part) <= delegation.MAX_CONTENT_CHARACTERS for part in parts)
    assert " ".join(parts) == text
    assert delegation.split_content("Short.") == ["Short."]


async def test_the_end_of_the_call_cancels_running_backend_work(backend):
    call = make_call()
    await start(call)
    blocked = Block()
    backend.add(blocked)
    await feed(call, caller("When are you open?"), delegation_created("item_1"))
    await wait_until(lambda: len(backend.requests) == 1)
    [running] = delegation.running_tasks(call)
    await delegation.on_call_end(call)
    assert running.cancelled()
    assert delegation.running_tasks(call) == []


async def test_a_repeated_delegation_event_starts_no_second_run(backend):
    call = make_call()
    await start(call)
    backend.add(say("I can give the staff a message."))
    event = delegation_created("item_1")
    await feed(call, caller("Can you fax my records?"), event)
    await delegation.on_session_event(call, event)
    await settle(call)
    assert len(call.sideband.results_for("item_1")) == 1


# ---------------------------------------------------------------- workflow loading at server start


def make_settings():
    return Settings(
        openai_api_key="sk-test", live_model="gpt-live-1.1", backend_provider="openai", aws_profile="default",
        aws_region="", bedrock_backend_model="", openai_backend_model="gpt-6-luna", sector="dental",
    )


def use_workflow_folder(monkeypatch, folder):
    """Make current_sector() return the dental sector with another workflow folder."""
    sector = dataclasses.replace(sector_module.load_sector("dental"), workflow_folder=folder)
    monkeypatch.setattr(sector_module, "current_sector", lambda: sector)


def test_loading_the_listener_module_calls_load_workflows_at_start(monkeypatch):
    real = workflows_module.load_workflows_at_start
    returned = []

    def spy(*args, **kwargs):
        result = real(*args, **kwargs)
        returned.append(result)
        return result

    monkeypatch.setattr(workflows_module, "load_workflows_at_start", spy)
    modules = {module.__name__: module for module in load_listeners()}
    assert len(returned) == 1
    assert modules["receptionist.listeners.delegation"].workflow_set is returned[0]


def test_a_missing_workflow_folder_stops_the_server_at_start(tmp_path, monkeypatch):
    missing = tmp_path / "missing_workflows"
    use_workflow_folder(monkeypatch, missing)
    with pytest.raises(SystemExit) as stop:
        create_app(make_settings(), client=SimpleNamespace(), prompts_dir=tmp_path, greeting_file=tmp_path / "none.md", web_dir=tmp_path)
    message = str(stop.value)
    assert message.startswith("Workflow error:")
    assert str(missing) in message


def test_a_bad_workflow_file_stops_the_server_at_start(tmp_path, monkeypatch):
    folder = tmp_path / "workflows"
    folder.mkdir()
    (folder / "fax.toml").write_text('name = "fax"\nprompt = "Send a fax."\ntools = ["send_fax"]\n', encoding="utf-8")
    use_workflow_folder(monkeypatch, folder)
    with pytest.raises(SystemExit) as stop:
        create_app(make_settings(), client=SimpleNamespace(), prompts_dir=tmp_path, greeting_file=tmp_path / "none.md", web_dir=tmp_path)
    message = str(stop.value)
    assert message.startswith("Workflow error:")
    assert str(folder / "fax.toml") in message and "send_fax" in message


# ---------------------------------------------------------------- a recorded-shape booking call through the listeners


async def test_a_booking_call_through_the_server_listeners_logs_the_delegation_event_and_a_tool_delay(tmp_path):
    """The listeners from load_listeners() get the events in the shape of the OpenAI documentation.

    The caller books an appointment with the dental tools. The write runs only after the caller's yes.
    The log file has the session.delegation.created events and the tool delay of the booking turn.
    """
    modules = {module.__name__.rsplit(".", 1)[-1]: module for module in load_listeners()}
    loaded_delegation = modules["delegation"]
    assert loaded_delegation is not delegation
    loaded_delegation.TRANSCRIPT_WAIT_SECONDS = 0.05
    modules["call_log"].LOG_FOLDER = tmp_path / "server_logs"
    fake = FakeBackend()
    loaded_delegation.backend_client = fake
    listeners = list(modules.values())
    call = make_call(listeners=listeners)

    async def session_event(event):
        await call_listeners(listeners, "on_session_event", call, event)

    async def page(time_ms, source, edge):
        await call_listeners(listeners, "on_audio_measurement", call, speech_edge(time_ms=time_ms, source=source, edge=edge))

    async def settle_loaded():
        for _ in range(100):
            tasks = loaded_delegation.running_tasks(call)
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)

    await call_listeners(listeners, "on_call_start", call)
    fake.add(
        select("book_appointment"),
        calls(("find_patient", IDENTITY), ("list_open_slots", {})),
        calls(("book_appointment", BOOKING)),
        say(READING),
    )
    # Turn 1: the caller asks for a booking. The receptionist reads the details.
    await page(0, "caller", "start")
    await session_event(caller(f"Hi, this is {PATIENT_NAME}. Book a cleaning at the first open time."))
    await page(2000, "caller", "end")
    await session_event(delegation_created("item_book_1", offset_ms=2050))
    await settle_loaded()
    assert slot_is_open(FIRST_SLOT)
    await page(2600, "receptionist", "start")
    await session_event(receptionist(READING))
    await page(5000, "receptionist", "end")

    # Turn 2: the caller says yes. The booking runs.
    fake.add(calls(("book_appointment", BOOKING)), say("You're booked."))
    await page(5500, "caller", "start")
    await session_event(caller("Yes, please."))
    await page(6200, "caller", "end")
    await session_event(delegation_created("item_book_2", offset_ms=6250))
    await settle_loaded()
    await page(6700, "receptionist", "start")
    await session_event(receptionist("You're booked."))
    await page(7500, "receptionist", "end")
    await call.finish()

    assert not slot_is_open(FIRST_SLOT)
    [log_file] = list((tmp_path / "server_logs").iterdir())
    records = read_records(log_file)
    delegation_events = [r["event"] for r in records if r["record"] == "session_event" and r["event"]["type"] == "session.delegation.created"]
    assert [event["delegation"]["id"] for event in delegation_events] == ["item_book_1", "item_book_2"]
    tool_delays = {r["delegation_id"]: r for r in records if r["record"] == "tool_delay"}
    assert set(tool_delays) == {"item_book_1", "item_book_2"}
    assert tool_delays["item_book_2"]["turn"] == 2
    turns = {r["turn"]: r for r in records if r["record"] == "turn_delay"}
    assert turns[2]["tool_delay_ms"] is not None and turns[2]["tool_delay_ms"] >= 0
    assert turns[2]["reply_delay_ms"] == 500.0
    writes = [(r["action"], r["delegation_id"]) for r in records if r["record"] == "delegation_write"]
    assert writes == [("stored", "item_book_1"), ("ran", "item_book_2")]
    assert [m["delegation_id"] for m in call.sideband.sent] == ["item_book_1", "item_book_2"]


# ---------------------------------------------------------------- direct results for lookups


async def test_a_free_time_question_gets_the_slot_list_without_a_second_backend_request(backend):
    backend.add(select("office_questions"), calls(("list_open_slots", {"date": "2026-12-15"})))
    call = make_call()
    await start(call)
    await feed(call, caller("Is next Tuesday at eight thirty free?"), delegation_created("item_1"))
    await settle(call)

    # One selection request and one workflow request. No request writes the reply.
    assert [request["kind"] for request in backend.requests] == ["respond", "respond"]
    [result] = [message["content"] for message in call.sideband.results_for("item_1")]
    assert result.startswith(delegation.DIRECT_RESULT_INTRO + " Result of list_open_slots: ")
    assert "Tuesday, December 15, 2026 at 8:30 AM" in result
    assert "slot_id" not in result and "slot-" not in result
    records = read_records(call_log.log_path(call))
    [direct] = [record for record in records if record["record"] == "delegation_direct_result"]
    assert (direct["workflow"], direct["tools"]) == ("office_questions", ["list_open_slots"])
    assert [record["delegation_id"] for record in records if record["record"] == "delegation_result"] == ["item_1"]


async def test_a_failed_lookup_lets_the_backend_model_write_the_reply(backend):
    backend.add(
        select("office_questions"),
        calls(("list_open_slots", {"date": "next Tuesday"})),
        say("Which date do you mean?"),
    )
    call = make_call()
    await start(call)
    await feed(call, caller("Is next Tuesday free?"), delegation_created("item_1"))
    await settle(call)

    assert backend.requests[-1]["kind"] == "results"
    assert [message["content"] for message in call.sideband.results_for("item_1")] == ["Which date do you mean?"]


async def test_a_workflow_with_a_write_tool_never_gets_a_direct_result(backend):
    """book_appointment has write tools, so the backend model writes the reply after a lookup."""
    backend.add(select("book_appointment"), calls(("list_open_slots", {"date": "2026-12-15"})), say("I have eight thirty."))
    call = make_call()
    await start(call)
    await feed(call, caller("I'd like to book a cleaning next Tuesday."), delegation_created("item_1"))
    await settle(call)

    assert [message["content"] for message in call.sideband.results_for("item_1")] == ["I have eight thirty."]


# ---------------------------------------------------------------- tool results for the whole call


async def test_a_later_delegation_gets_the_tool_results_of_earlier_delegations(backend):
    """The first lookup result was not spoken in full. The next backend request still has the open times."""
    backend.add(select("office_questions"), calls(("list_open_slots", {"date": "2026-12-15"})))
    call = make_call()
    await start(call)
    await feed(call, caller("Is Tuesday, December fifteenth free?"), delegation_created("item_1"))
    await settle(call)

    backend.add(say("Eight thirty is open."))
    await feed(call, receptionist("Tuesday has some times."), caller(" Which is the first one?"), delegation_created("item_2"))
    await settle(call)

    prompt = backend.requests[-1]["prompt"]
    assert "Tool results of earlier requests in this call" in prompt
    earlier = [json.loads(line) for line in prompt.split("\n") if line.startswith('{"tool": ')]
    assert [(entry["tool"], entry["arguments"]) for entry in earlier] == [("list_open_slots", {"date": "2026-12-15"})]
    # The backend model needs the slot IDs for a booking, so the earlier results keep the IDs.
    assert [slot["slot_id"] for slot in earlier[0]["result"]["slots"]][0].startswith("slot-")


async def test_the_first_delegation_has_no_earlier_results(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    assert all("Tool results of earlier requests" not in request["prompt"] for request in backend.requests)


def test_earlier_results_text_leaves_out_the_oldest_results_first():
    history = [{"tool": f"tool_{number}", "arguments": {}, "result": {"text": "x" * 50}} for number in range(10)]
    text = delegation.earlier_results_text(history, limit=300)
    lines = text.split("\n")
    assert len(text) <= 300
    assert [json.loads(line)["tool"] for line in lines] == [f"tool_{number}" for number in range(10 - len(lines), 10)]


# ---------------------------------------------------------------- choose_workflow with the current workflow


async def test_the_workflow_prompt_names_the_current_task_and_forbids_choosing_it_again(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    prompt = backend.requests[-1]["prompt"]
    assert "The current task is book_appointment." in prompt
    assert "Never call choose_workflow with the name of the current task." in prompt


async def test_choosing_the_current_workflow_with_reply_text_sends_the_text_without_a_follow_up(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    count = len(backend.requests)
    backend.add(calls_with_text("Which day would you like?", (SELECT, {"workflow": "book_appointment"})))
    await feed(call, receptionist("Anything else?"), caller(" Actually, what day is good?"), delegation_created("item_2"))
    await settle(call)

    assert len(backend.requests) == count + 1
    assert [message["content"] for message in call.sideband.results_for("item_2")] == ["Which day would you like?"]


async def test_choosing_the_current_workflow_without_text_still_gets_a_follow_up(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    count = len(backend.requests)
    backend.add(calls((SELECT, {"workflow": "book_appointment"})), say("Which day would you like?"))
    await feed(call, receptionist("Anything else?"), caller(" Actually, what day is good?"), delegation_created("item_2"))
    await settle(call)

    assert len(backend.requests) == count + 2
    assert [message["content"] for message in call.sideband.results_for("item_2")] == ["Which day would you like?"]


# ---------------------------------------------------------------- the reading starts with the confirmation question


async def test_speech_before_the_confirmation_question_is_not_the_reading(backend):
    """The receptionist says "One moment." and the caller says yes while the backend model still writes the question."""
    blocked = Block()
    backend.add(
        select("book_appointment"),
        calls(("find_patient", IDENTITY), ("list_open_slots", {})),
        calls(("book_appointment", BOOKING)),
        blocked,
        # Delegation item_2 runs while delegation item_1 waits at the block.
        calls(("book_appointment", BOOKING)),
        say("Please say yes to the details first."),
        # Delegation item_1 continues after the block.
        say(READING),
    )
    call = make_call()
    await start(call)
    await feed(call, receptionist("Hello, how can I help?"), caller(f"Hi, this is {PATIENT_NAME}. Book a cleaning at the first open time."))
    await feed(call, delegation_created("item_1"))
    await wait_until(lambda: delegation.pending_write(call) is not None)
    await feed(call, receptionist("One moment."), caller(" Yes, please book it."), delegation_created("item_2"))
    await wait_until(lambda: call.sideband.results_for("item_2"))

    # The server has not sent the question of item_1, so "One moment." is not the reading.
    assert slot_is_open(FIRST_SLOT)
    blocked.event.set()
    await settle(call)
    assert [message["content"] for message in call.sideband.results_for("item_1")] == [READING]

    backend.add(calls(("book_appointment", BOOKING)), say("You're booked."))
    await feed(call, receptionist(READING), caller(" Yes."), delegation_created("item_3"))
    await settle(call)

    assert not slot_is_open(FIRST_SLOT)
    records = read_records(call_log.log_path(call))
    writes = [(r["action"], r["delegation_id"]) for r in records if r["record"] == "delegation_write"]
    assert writes == [("stored", "item_1"), ("waiting", "item_2"), ("ran", "item_3")]


async def test_the_prompt_of_a_waiting_write_says_that_only_a_clear_yes_counts(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    backend.add(say("Shall I book the visit?"))
    await feed(call, receptionist(READING), caller(" Great, thank you. Bye."), delegation_created("item_2"))
    await settle(call)

    prompt = backend.requests[-1]["prompt"]
    assert "Only a clear yes" in prompt
    assert "A thank-you, a goodbye or a question is not a yes" in prompt
    assert "ask the caller again" in prompt


# ---------------------------------------------------------------- a second request after a slow backend request


def openai_tool_calls(number):
    return [
        SimpleNamespace(type="function_call", id=f"fc_{number}_1", call_id=f"call_{number}_1", name=SELECT,
                        arguments=json.dumps({"workflow": "office_questions"})),
        SimpleNamespace(type="function_call", id=f"fc_{number}_2", call_id=f"call_{number}_2", name="get_office_info",
                        arguments=json.dumps({"topic": "hours"})),
    ]


async def test_a_slow_backend_request_sent_twice_runs_each_tool_once(monkeypatch):
    from receptionist import backend as backend_module
    from receptionist.backend.openai_client import OpenAIBackendClient

    monkeypatch.setattr(backend_module, "SECOND_REQUEST_AFTER_SECONDS", 0.05)
    sent = []

    async def create(**request):
        number = len(sent) + 1
        sent.append(request)
        # The first request answers after the second request. The answer of the second request is used.
        await asyncio.sleep(0.3 if number == 1 else 0.0)
        response = SimpleNamespace(id=f"resp_{number}", output=openai_tool_calls(number), usage=None)
        return SimpleNamespace(parse=lambda: response, headers={"openai-processing-ms": str(100 * number)})

    sdk = SimpleNamespace(responses=SimpleNamespace(with_raw_response=SimpleNamespace(create=create)))
    settings = Settings(
        openai_api_key="test-key-not-real", live_model="gpt-live-1.1", backend_provider="openai", aws_profile="default",
        aws_region="", bedrock_backend_model="", openai_backend_model="gpt-6-luna",
    )
    monkeypatch.setattr(delegation, "backend_client", OpenAIBackendClient(settings, client=sdk))
    call = make_call()
    await start(call)
    await feed(call, caller("When are you open?"), delegation_created("item_1"))
    await settle(call)
    await asyncio.sleep(0.4)

    assert len(sent) == 2
    assert sent[0] == sent[1]
    records = read_records(call_log.log_path(call))
    assert [r["tool"] for r in records if r["record"] == "delegation_tool"] == ["get_office_info"]
    [backend_record] = [r for r in records if r["record"] == "delegation_backend"]
    assert (backend_record["requests_sent"], backend_record["answer_from"]) == (2, 2)
    assert backend_record["provider_latency_ms"] == 200.0


# ---------------------------------------------------------------- the earlier results while a write is pending


async def test_a_pending_write_leaves_the_stored_write_result_out_of_the_earlier_results(backend):
    """OpenAI answered slowly when the prompt had the stored write result and the pending note together."""
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    backend.add(say("Shall I book the visit?"))
    await feed(call, receptionist(READING), caller(" Hmm."), delegation_created("item_2"))
    await settle(call)

    prompt = backend.requests[-1]["prompt"]
    assert "A write waits for the caller's yes" in prompt
    assert CONFIRMATION_REQUIRED not in prompt
    assert CONFIRMATION_STILL_REQUIRED not in prompt
    # The other earlier results stay.
    assert '"tool": "find_patient"' in prompt
    assert '"tool": "list_open_slots"' in prompt


async def test_after_the_write_ran_the_earlier_results_have_every_result(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    await read_and_hear_yes(call)
    backend.add(calls(("book_appointment", BOOKING)), say("You're booked."))
    await feed(call, delegation_created("item_2"))
    await settle(call)
    backend.add(say("Anything else?"))
    await feed(call, receptionist("You're booked."), caller(" Thanks."), delegation_created("item_3"))
    await settle(call)

    prompt = backend.requests[-1]["prompt"]
    assert "A write waits for the caller's yes" not in prompt
    assert CONFIRMATION_REQUIRED in prompt
    assert '"tool": "book_appointment"' in prompt


# ---------------------------------------------------------------- the call of 2026-12-15 10:31


OLD_REASON = load_data("appointments.json")[0]["reason"]


async def test_a_question_after_the_reading_does_not_run_the_write(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    question = "When did I say it's a cleaning and an exam"
    backend.add(calls(("book_appointment", BOOKING)), say("Sorry. What is the visit for?"))
    await feed(call, receptionist(READING), caller(question), delegation_created("item_2"))
    await settle(call)

    assert slot_is_open(FIRST_SLOT)
    result = backend.results_of("book_appointment")[-1]
    assert result["error_code"] == CONFIRMATION_STILL_REQUIRED
    assert question in result["error"]
    [waiting] = [r for r in read_records(call_log.log_path(call)) if r["record"] == "delegation_write" and r["action"] == "waiting"]
    assert waiting["caller_reply"] == question

    backend.add(calls(("book_appointment", BOOKING)), say("You're booked."))
    await feed(call, receptionist("Shall I book the visit?"), caller("Sí, por favor."), delegation_created("item_3"))
    await settle(call)
    assert not slot_is_open(FIRST_SLOT)


async def test_the_booking_workflow_gets_no_reason_of_an_old_appointment(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    backend.add(say("Shall I book the visit?"))
    await feed(call, receptionist(READING), caller("Hmm."), delegation_created("item_2"))
    await settle(call)

    [found] = backend.results_of("find_patient")
    [appointment] = found["patients"][0]["appointments"]
    assert appointment["appointment_id"] == "appointment-1" and "start" in appointment
    assert "reason" not in appointment
    # The earlier results in the prompt of the next delegation have no old reason either.
    assert '"tool": "find_patient"' in backend.requests[-1]["prompt"]
    assert OLD_REASON not in backend.requests[-1]["prompt"]


async def test_the_cancel_workflow_still_gets_the_reason_of_the_appointment(backend):
    """The receptionist repeats the reason of the appointment before a cancellation."""
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    backend.add(select("reschedule_or_cancel"), calls(("find_patient", IDENTITY)), say("Cancel the visit?"))
    await feed(call, receptionist(READING), caller("No. Cancel my old appointment."), delegation_created("item_2"))
    await settle(call)

    assert OLD_REASON in backend.requests[-2]["prompt"]
    assert backend.results_of("find_patient")[-1]["patients"][0]["appointments"][0]["reason"] == OLD_REASON


async def test_one_delegation_changes_the_workflow_at_most_once(backend):
    call = make_call()
    await start(call)
    await first_booking_request(call, backend)
    count = len(backend.requests)
    backend.add(
        select("office_questions"),
        select("book_appointment"),
        calls((SELECT, {"workflow": "book_appointment"}), ("list_open_slots", {})),
    )
    await feed(call, receptionist("Anything else?"), caller("What's the earliest appointment"), delegation_created("item_2"))
    await settle(call)

    assert delegation.current_workflow(call) == "office_questions"
    changes = [r for r in read_records(call_log.log_path(call)) if r["record"] == "delegation_workflow" and r["delegation_id"] == "item_2"]
    assert [(r["previous"], r["workflow"]) for r in changes] == [("book_appointment", "office_questions")]
    after_change = backend.requests[count + 1]
    assert SELECT not in after_change["tools"] and SELECT not in after_change["prompt"]
    assert backend.results_of(SELECT)[-1]["error_code"] == "workflow_already_changed"
    [result] = [message["content"] for message in call.sideband.results_for("item_2")]
    assert "Result of list_open_slots: " in result

    # The next delegation can change the workflow again.
    backend.add(select("book_appointment"), say("Which time would you like?"))
    await feed(call, receptionist("Two p.m. today."), caller("Book the latter"), delegation_created("item_3"))
    await settle(call)
    assert delegation.current_workflow(call) == "book_appointment"
