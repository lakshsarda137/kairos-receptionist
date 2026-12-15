"""Tests for receptionist/listeners/delays.py.

Each test passes hand-written page messages and session events to the listener, because
no real call has been recorded yet. The page messages use the format in
receptionist/events.py. The time_ms values are page clock times. The tool delay uses the
server clock, which the tests replace with FakeClock.

No delegation exists yet, so the tests call delays.tool_result_sent() where the
Delegation runner will call it after the runner sends the result.
"""

import asyncio
import importlib
import json
import logging
import socket
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from receptionist import events
from receptionist.listeners import load_listeners
from receptionist.server import STATE, create_app
from receptionist.settings import Settings

delays = importlib.import_module("receptionist.listeners.delays")
call_log = importlib.import_module("receptionist.listeners.call_log")

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}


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
def log_folder(tmp_path, monkeypatch):
    folder = tmp_path / "logs"
    monkeypatch.setattr(call_log, "LOG_FOLDER", folder)
    return folder


class FakeClock:
    """Replaces the server clock. The test sets clock.now before each step."""

    def __init__(self, now=1_797_000_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(delays, "_now_ms", fake)
    return fake


class FakeCall:
    """Replaces the Call object of receptionist/sideband.py. Records each message to the page."""

    def __init__(self, session_id="live_test_1"):
        self.session_id = session_id
        self.created_at_ms = 1_797_000_000_000.0
        self.sideband = None
        self.page_messages = []

    async def send_to_page(self, message):
        self.page_messages.append(message)


# ---------------------------------------------------------------- recorded messages

T0 = 1_797_000_000_000.0


def speech(t, source, edge):
    return events.speech_edge(time_ms=T0 + t, source=source, edge=edge)


def levels(start, end, mic, reply):
    """One audio.level message every 100 milliseconds, as the page sends the levels."""
    return [events.audio_level(time_ms=T0 + t, mic_level=mic, reply_level=reply) for t in range(start, end, 100)]


def delegation_created(delegation_id, offset_ms=0):
    return {
        "type": "session.delegation.created",
        "event_id": f"event_{delegation_id}",
        "offset_ms": offset_ms,
        "delegation": {"id": delegation_id, "type": "delegation", "target": "client"},
    }


# The caller speaks from 0 to 1500 ms. The reply starts at 2100 ms: reply delay 600 ms.
NO_TOOL_TURN = (
    [speech(0, "caller", "start")]
    + levels(0, 1500, 0.7, 0.0)
    + [speech(1500, "caller", "end")]
    + levels(1500, 2100, 0.02, 0.0)
    + [speech(2100, "receptionist", "start")]
    + levels(2100, 4000, 0.02, 0.6)
    + [speech(4000, "receptionist", "end")]
)

# The second turn of the same call. The reply starts 450 ms after the caller stops.
SECOND_TURN = [
    speech(6000, "caller", "start"),
    speech(7000, "caller", "end"),
    speech(7450, "receptionist", "start"),
    speech(9000, "receptionist", "end"),
]


async def play(call, messages):
    """Pass each page message to the listener, as the server does."""
    for message in messages:
        checked = events.parse_page_message(json.dumps(message))
        await delays.on_audio_measurement(call, checked)


def turn_delay(turn, reply, tool, answer="reply"):
    """The page message of one turn. By default, a turn without a tool delay has the reply delay as the time to answer."""
    if answer == "reply":
        answer = reply if tool is None else None
    return events.turn_delay(turn=turn, reply_delay_ms=reply, tool_delay_ms=tool, answer_ms=answer)


# ---------------------------------------------------------------- reply delay


async def test_the_reply_delay_is_from_the_caller_end_to_the_reply_start():
    call = FakeCall()
    await delays.on_call_start(call)
    await play(call, NO_TOOL_TURN)
    assert delays.turn_delays(call) == [{"turn": 1, "reply_delay_ms": 600.0, "tool_delay_ms": None, "answer_ms": 600.0}]


async def test_a_turn_without_a_tool_is_sent_to_the_page_when_the_reply_audio_ends():
    """The page can close the page socket before session.closed, so the turn is not held until the turn ends."""
    call = FakeCall()
    await delays.on_call_start(call)
    await play(call, NO_TOOL_TURN[:-1])
    assert call.page_messages == []
    await play(call, NO_TOOL_TURN[-1:])
    assert call.page_messages == [turn_delay(1, 600.0, None)]
    # The next turn does not send turn 1 a second time.
    await play(call, SECOND_TURN)
    assert call.page_messages == [turn_delay(1, 600.0, None), turn_delay(2, 450.0, None)]


async def test_the_last_turn_is_sent_to_the_page_at_session_closed():
    call = FakeCall()
    await delays.on_call_start(call)
    await play(call, NO_TOOL_TURN + SECOND_TURN)
    await delays.on_session_event(call, {"type": "session.closed", "event_id": "event_end", "reason": "close_requested"})
    assert call.page_messages == [turn_delay(1, 600.0, None), turn_delay(2, 450.0, None)]
    # The call end after session.closed sends nothing more.
    await delays.on_call_end(call)
    assert len(call.page_messages) == 2


async def test_the_last_turn_is_sent_at_the_call_end_when_no_session_closed_arrives():
    call = FakeCall()
    await delays.on_call_start(call)
    await play(call, NO_TOOL_TURN)
    await delays.on_call_end(call)
    assert call.page_messages == [turn_delay(1, 600.0, None)]


async def test_audio_levels_alone_change_nothing():
    call = FakeCall()
    await play(call, levels(0, 3000, 0.8, 0.0) + levels(3000, 6000, 0.0, 0.8))
    assert delays.turn_delays(call) == []
    assert call.page_messages == []


async def test_a_pause_in_the_caller_speech_keeps_one_turn():
    """The caller speaks twice before the reply. The reply delay starts at the second end."""
    call = FakeCall()
    await play(call, [
        speech(0, "caller", "start"),
        speech(1000, "caller", "end"),
        speech(1400, "caller", "start"),
        speech(2000, "caller", "end"),
        speech(2700, "receptionist", "start"),
        speech(4000, "receptionist", "end"),
    ])
    assert delays.turn_delays(call) == [{"turn": 1, "reply_delay_ms": 700.0, "tool_delay_ms": None, "answer_ms": 700.0}]


async def test_only_the_first_reply_audio_of_a_turn_counts():
    call = FakeCall()
    await play(call, NO_TOOL_TURN + [speech(5000, "receptionist", "start"), speech(5500, "receptionist", "end")])
    assert delays.turn_delays(call)[0]["reply_delay_ms"] == 600.0


async def test_a_reply_that_starts_during_caller_speech_has_no_reply_delay():
    call = FakeCall()
    await play(call, [
        speech(0, "caller", "start"),
        speech(800, "receptionist", "start"),
        speech(1500, "caller", "end"),
        speech(2500, "receptionist", "end"),
    ])
    assert delays.turn_delays(call) == [{"turn": 1, "reply_delay_ms": None, "tool_delay_ms": None, "answer_ms": None}]


async def test_caller_speech_over_a_reply_starts_a_new_turn():
    call = FakeCall()
    await play(call, [
        speech(0, "caller", "start"),
        speech(1000, "caller", "end"),
        speech(1500, "receptionist", "start"),
        speech(2500, "caller", "start"),
        speech(2700, "receptionist", "end"),
        speech(3500, "caller", "end"),
        speech(4100, "receptionist", "start"),
        speech(5000, "receptionist", "end"),
    ])
    assert delays.turn_delays(call) == [
        {"turn": 1, "reply_delay_ms": 500.0, "tool_delay_ms": None, "answer_ms": 500.0},
        {"turn": 2, "reply_delay_ms": 600.0, "tool_delay_ms": None, "answer_ms": 600.0},
    ]
    assert call.page_messages == [turn_delay(1, 500.0, None), turn_delay(2, 600.0, None)]


async def test_the_greeting_before_any_caller_speech_is_not_a_turn():
    call = FakeCall()
    await play(call, [speech(0, "receptionist", "start"), speech(1500, "receptionist", "end")] + [
        {**message, "time_ms": message["time_ms"] + 2000} for message in NO_TOOL_TURN
    ])
    assert delays.turn_delays(call) == [{"turn": 1, "reply_delay_ms": 600.0, "tool_delay_ms": None, "answer_ms": 600.0}]


# ---------------------------------------------------------------- tool delay


async def test_the_tool_delay_is_from_the_delegation_event_to_the_result(clock):
    call = FakeCall()
    await play(call, [speech(0, "caller", "start"), speech(1500, "caller", "end")])
    clock.now = 10_000.0
    await delays.on_session_event(call, delegation_created("item_1"))
    await play(call, [speech(2100, "receptionist", "start"), speech(2900, "receptionist", "end")])
    clock.now = 11_250.0
    assert await delays.tool_result_sent(call, "item_1") == 1250.0
    assert delays.turn_delays(call) == [{"turn": 1, "reply_delay_ms": 600.0, "tool_delay_ms": 1250.0, "answer_ms": None}]


async def test_a_turn_with_both_delays_is_sent_to_the_page_at_once(clock):
    call = FakeCall()
    await play(call, [speech(0, "caller", "start"), speech(1500, "caller", "end")])
    clock.now = 10_000.0
    await delays.on_session_event(call, delegation_created("item_1"))
    await play(call, [speech(2100, "receptionist", "start")])
    assert call.page_messages == []
    clock.now = 10_900.0
    await delays.tool_result_sent(call, "item_1")
    assert call.page_messages == [turn_delay(1, 600.0, 900.0)]
    # The end of the turn sends nothing more for turn 1.
    await play(call, [speech(2900, "receptionist", "end")] + SECOND_TURN)
    await delays.on_call_end(call)
    assert call.page_messages == [turn_delay(1, 600.0, 900.0), turn_delay(2, 450.0, None)]


async def test_a_result_before_the_reply_audio_waits_for_the_reply_delay(clock):
    call = FakeCall()
    await play(call, [speech(0, "caller", "start"), speech(1500, "caller", "end")])
    clock.now = 10_000.0
    await delays.on_session_event(call, delegation_created("item_1"))
    clock.now = 10_300.0
    await delays.tool_result_sent(call, "item_1")
    assert call.page_messages == []
    await play(call, [speech(2100, "receptionist", "start")])
    # The result came before the reply audio, so the reply is the answer.
    assert call.page_messages == [turn_delay(1, 600.0, 300.0, answer=600.0)]


async def test_two_delegations_in_one_turn_report_the_longer_tool_delay(clock):
    call = FakeCall()
    await play(call, [speech(0, "caller", "start"), speech(1500, "caller", "end"), speech(2100, "receptionist", "start")])
    clock.now = 10_000.0
    await delays.on_session_event(call, delegation_created("item_1"))
    clock.now = 10_100.0
    await delays.on_session_event(call, delegation_created("item_2"))
    clock.now = 10_700.0
    await delays.tool_result_sent(call, "item_1")
    assert call.page_messages == []
    clock.now = 11_600.0
    await delays.tool_result_sent(call, "item_2")
    assert call.page_messages == [turn_delay(1, 600.0, 1500.0)]


async def test_a_delegation_during_the_reply_audio_holds_the_turn_until_the_result(clock):
    """GPT-Live can send the delegation event after the reply audio starts. The page must not get "No tool" first."""
    call = FakeCall()
    await play(call, [speech(0, "caller", "start"), speech(1500, "caller", "end"), speech(2100, "receptionist", "start")])
    clock.now = 10_000.0
    await delays.on_session_event(call, delegation_created("item_1"))
    await play(call, [speech(2900, "receptionist", "end")])
    assert call.page_messages == []
    clock.now = 11_200.0
    await delays.tool_result_sent(call, "item_1")
    assert call.page_messages == [turn_delay(1, 600.0, 1200.0)]


async def test_a_turn_that_ends_before_the_result_is_sent_again_with_the_late_tool_delay(clock):
    call = FakeCall()
    await play(call, [speech(0, "caller", "start"), speech(1500, "caller", "end")])
    clock.now = 10_000.0
    await delays.on_session_event(call, delegation_created("item_1"))
    await play(call, [speech(2100, "receptionist", "start"), speech(2900, "receptionist", "end")] + SECOND_TURN[:1])
    assert call.page_messages == [turn_delay(1, 600.0, None, answer=None)]
    # The late result belongs to turn 1. The page replaces the row of turn 1 with the second message.
    clock.now = 14_000.0
    assert await delays.tool_result_sent(call, "item_1") == 4000.0
    assert delays.turn_delays(call)[0] == {"turn": 1, "reply_delay_ms": 600.0, "tool_delay_ms": 4000.0, "answer_ms": None}
    assert call.page_messages == [turn_delay(1, 600.0, None, answer=None), turn_delay(1, 600.0, 4000.0)]


async def test_the_time_to_answer_runs_to_the_first_speech_after_the_result(clock):
    """The reply delay measures the acknowledgment. The time to answer measures the answer after the result."""
    call = FakeCall()
    await play(call, [speech(0, "caller", "start"), speech(1500, "caller", "end")])
    clock.now = 1_700.0
    await delays.on_session_event(call, delegation_created("item_1"))
    await play(call, [speech(2100, "receptionist", "start"), speech(3000, "receptionist", "end")])
    clock.now = 4_200.0
    await delays.tool_result_sent(call, "item_1")
    assert call.page_messages == [turn_delay(1, 600.0, 2500.0, answer=None)]
    await play(call, [speech(5000, "receptionist", "start"), speech(7000, "receptionist", "end")])
    assert call.page_messages[-1] == turn_delay(1, 600.0, 2500.0, answer=3500.0)
    assert delays.turn_delays(call)[0]["answer_ms"] == 3500.0


async def test_speech_that_started_before_the_result_is_not_the_answer(clock):
    """The receptionist speaks from the acknowledgment into the answer without a pause. The page reports no new start."""
    call = FakeCall()
    await play(call, [speech(0, "caller", "start"), speech(1500, "caller", "end")])
    clock.now = 1_700.0
    await delays.on_session_event(call, delegation_created("item_1"))
    await play(call, [speech(2100, "receptionist", "start")])
    clock.now = 4_200.0
    await delays.tool_result_sent(call, "item_1")
    await play(call, [speech(7000, "receptionist", "end")] + SECOND_TURN)
    assert delays.turn_delays(call)[0]["answer_ms"] is None


async def test_a_second_result_for_one_delegation_keeps_the_first_time(clock):
    call = FakeCall()
    await play(call, [speech(0, "caller", "start"), speech(1500, "caller", "end")])
    clock.now = 10_000.0
    await delays.on_session_event(call, delegation_created("item_1"))
    clock.now = 10_500.0
    await delays.tool_result_sent(call, "item_1")
    clock.now = 12_000.0
    assert await delays.tool_result_sent(call, "item_1") == 500.0


async def test_a_result_for_an_unknown_delegation_writes_a_warning(caplog):
    call = FakeCall()
    with caplog.at_level(logging.WARNING, logger=delays.log.name):
        assert await delays.tool_result_sent(call, "item_unknown") is None
    assert "item_unknown" in caplog.text
    assert call.page_messages == []


async def test_a_delegation_before_any_caller_speech_belongs_to_the_first_turn(clock):
    call = FakeCall()
    clock.now = 10_000.0
    await delays.on_session_event(call, delegation_created("item_1"))
    await play(call, NO_TOOL_TURN)
    clock.now = 10_800.0
    await delays.tool_result_sent(call, "item_1")
    assert delays.turn_delays(call) == [{"turn": 1, "reply_delay_ms": 600.0, "tool_delay_ms": 800.0, "answer_ms": None}]


async def test_each_call_has_its_own_turns(clock):
    first, second = FakeCall("live_one"), FakeCall("live_two")
    await play(first, [speech(0, "caller", "start"), speech(1000, "caller", "end")])
    await play(second, [speech(0, "receptionist", "start")])
    await play(first, [speech(1300, "receptionist", "start")])
    assert delays.turn_delays(first) == [{"turn": 1, "reply_delay_ms": 300.0, "tool_delay_ms": None, "answer_ms": 300.0}]
    assert delays.turn_delays(second) == []


async def test_a_failed_send_to_the_page_writes_an_error_and_raises_nothing(caplog):
    call = FakeCall()

    async def broken_send(message):
        raise ConnectionResetError("page closed")

    call.send_to_page = broken_send
    with caplog.at_level(logging.ERROR, logger=delays.log.name):
        await play(call, NO_TOOL_TURN + SECOND_TURN)
    assert "ConnectionResetError" in caplog.text


# ---------------------------------------------------------------- the delays in the call log


def read_records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


async def test_the_delays_are_written_to_the_call_log(log_folder, clock):
    call = FakeCall()
    await call_log.on_call_start(call)
    await delays.on_call_start(call)
    await play(call, [speech(0, "caller", "start"), speech(1500, "caller", "end")])
    clock.now = 10_000.0
    await delays.on_session_event(call, delegation_created("item_1"))
    await play(call, [speech(2100, "receptionist", "start"), speech(2900, "receptionist", "end")])
    clock.now = 11_000.0
    await delays.tool_result_sent(call, "item_1")
    await play(call, SECOND_TURN)
    await call_log.on_call_end(call)
    await delays.on_call_end(call)

    records = read_records(call_log.log_path(call))
    reply = [(r["turn"], r["reply_delay_ms"]) for r in records if r["record"] == "reply_delay"]
    tool = [(r["turn"], r["delegation_id"], r["tool_delay_ms"]) for r in records if r["record"] == "tool_delay"]
    turns = [(r["turn"], r["reply_delay_ms"], r["tool_delay_ms"], r["answer_ms"]) for r in records if r["record"] == "turn_delay"]
    assert reply == [(1, 600.0), (2, 450.0)]
    assert tool == [(1, "item_1", 1000.0)]
    assert [turn[:3] for turn in turns] == [(1, 600.0, 1000.0), (2, 450.0, None)]
    # Each turn_delay record matches the message to the page.
    assert [turn_delay(*turn) for turn in turns] == call.page_messages


# ---------------------------------------------------------------- through the real server


class FakeSidebandConnection:
    """Replaces the OpenAI sideband connection. Delivers the session events that a test puts in the queue."""

    def __init__(self):
        self.queue = asyncio.Queue()
        self.instructions = []
        self.session = SimpleNamespace(
            close=self._close,
            instructions=SimpleNamespace(append=self._append),
            commentary=SimpleNamespace(append=self._append),
        )

    async def _append(self, *, content, delegation_id, event_id=None):
        self.instructions.append({"content": content, "delegation_id": delegation_id, "event_id": event_id})

    async def _close(self, event_id=None):
        await self.queue.put({"type": "session.closed", "event_id": "event_closed", "reason": "close_requested"})

    def __aiter__(self):
        return self

    async def __anext__(self):
        event = await self.queue.get()
        return SimpleNamespace(to_dict=lambda event=event: dict(event))


class FakeOpenAI:
    """Replaces openai.AsyncOpenAI for the server. Sends no request over the network."""

    def __init__(self):
        self.connection = FakeSidebandConnection()
        self.sideband_ready = asyncio.Event()
        self.live = SimpleNamespace(create=self._create, sideband=SimpleNamespace(connect=self._connect))

    async def _create(self, *, session, transport):
        return SimpleNamespace(session=SimpleNamespace(id="live_test_1"), transport=SimpleNamespace(sdp="answer"))

    def _connect(self, *, session_id):
        owner = self

        class Manager:
            async def __aenter__(self):
                owner.sideband_ready.set()
                return owner.connection

            async def __aexit__(self, *exc):
                return False

        return Manager()


async def wait_until(condition, timeout=3.0):
    for _ in range(int(timeout / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the condition did not become true in time")


class NeverAnsweringBackend:
    """Replaces the backend model client of the delegation listener. Sends no request and returns no response.

    The delegation of the server test waits until the call ends. The end of the call cancels the delegation.
    """

    async def respond(self, prompt, conversation, tools):
        await asyncio.Event().wait()

    async def send_tool_results(self, previous, results):
        await asyncio.Event().wait()


async def test_the_real_server_writes_one_log_file_with_events_and_delays(tmp_path, monkeypatch):
    """load_listeners() creates new module objects. delays.py writes through the call_log.py of the same load."""
    (tmp_path / "web").mkdir()
    folder = tmp_path / "server_logs"
    modules = {module.__name__: module for module in load_listeners()}
    loaded_call_log = modules["receptionist.listeners.call_log"]
    loaded_delays = modules["receptionist.listeners.delays"]
    assert loaded_call_log is not call_log
    monkeypatch.setattr(loaded_call_log, "LOG_FOLDER", folder)
    monkeypatch.setattr(modules["receptionist.listeners.delegation"], "backend_client", NeverAnsweringBackend())

    fake = FakeOpenAI()
    settings = Settings(
        openai_api_key="sk-test", live_model="gpt-live-1.1", backend_provider="openai", aws_profile="default",
        aws_region="", bedrock_backend_model="", openai_backend_model="gpt-6-luna",
        tool_adapter="placeholder.adapter", workflow_folder="placeholder/workflows",
    )
    app = create_app(
        settings, client=fake, listeners=list(modules.values()), prompts_dir=tmp_path,
        greeting_file=tmp_path / "none.md", web_dir=tmp_path / "web",
    )
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        response = await client.post("/api/session", json={"sdp": "offer"})
        assert response.status == 201
        await asyncio.wait_for(fake.sideband_ready.wait(), timeout=3)
        call = app[STATE]["calls"]["live_test_1"]
        page = await client.ws_connect("/api/calls/live_test_1/page")

        def records():
            path = loaded_call_log.log_path(call)
            return read_records(path) if path and path.exists() else []

        async def send_page(messages):
            for message in messages:
                await page.send_str(json.dumps(message))
            count = len(messages)
            await wait_until(lambda: sum(r["record"] == "audio_measurement" for r in records()) >= send_page.total + count)
            send_page.total += count

        send_page.total = 0

        async def send_event(event):
            before = sum(r["record"] == "session_event" for r in records())
            await fake.connection.queue.put(event)
            await wait_until(lambda: sum(r["record"] == "session_event" for r in records()) > before)

        await send_page([speech(0, "caller", "start")] + levels(0, 1500, 0.7, 0.0) + [speech(1500, "caller", "end")])
        await send_event({"type": "session.input_transcript.delta", "event_id": "event_2", "delta": "Book a cleaning.", "start_ms": 100, "end_ms": 1400})
        await send_event(delegation_created("item_1", offset_ms=1550))
        await send_page([speech(2100, "receptionist", "start")])
        await send_event({"type": "session.output_transcript.delta", "event_id": "event_4", "delta": "One moment.", "start_ms": 2100, "end_ms": 2700})
        assert await loaded_delays.tool_result_sent(call, "item_1") is not None
        first_message = await asyncio.wait_for(page.receive_json(), timeout=2)
        # The caller speech at 10000 ms starts turn 3, so turn 2 ends and is sent to the page.
        await send_page([speech(2900, "receptionist", "end")] + SECOND_TURN + [speech(10000, "caller", "start")])
        second_message = await asyncio.wait_for(page.receive_json(), timeout=2)
        await page.close()
        await asyncio.wait_for(call.ended.wait(), timeout=3)
    finally:
        await client.close()

    files = list(folder.iterdir())
    assert len(files) == 1
    logged = read_records(files[0])
    assert all("server_time_ms" in record for record in logged)
    logged_types = [r["event"]["type"] for r in logged if r["record"] == "session_event"]
    assert logged_types == [
        "session.input_transcript.delta", "session.delegation.created", "session.output_transcript.delta", "session.closed",
    ]
    assert sum(r["record"] == "audio_measurement" for r in logged) == 1 + 15 + 1 + 1 + 1 + len(SECOND_TURN) + 1
    reply = [(r["turn"], r["reply_delay_ms"]) for r in logged if r["record"] == "reply_delay"]
    assert reply == [(1, 600.0), (2, 450.0)]
    assert [r["delegation_id"] for r in logged if r["record"] == "tool_delay"] == ["item_1"]
    turns = [r for r in logged if r["record"] == "turn_delay"]
    # Turn 3 has caller speech and no reply. The listener writes turn 3 at session.closed.
    assert [(r["turn"], r["reply_delay_ms"]) for r in turns] == [(1, 600.0), (2, 450.0), (3, None)]
    # The page shows the same reply delays as the log.
    assert first_message["type"] == "turn.delay"
    assert (first_message["turn"], first_message["reply_delay_ms"]) == (1, 600.0)
    assert first_message["tool_delay_ms"] == turns[0]["tool_delay_ms"]
    assert second_message == events.turn_delay(turn=2, reply_delay_ms=450.0, tool_delay_ms=None, answer_ms=450.0)
    assert [r for r in logged if r["record"] == "transcript"][0]["entries"] == [
        {"speaker": "caller", "text": "Book a cleaning.", "start_ms": 100, "end_ms": 1400},
        {"speaker": "receptionist", "text": "One moment.", "start_ms": 2100, "end_ms": 2700},
    ]
