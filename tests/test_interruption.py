"""Tests for receptionist/listeners/interruption.py.

Each test feeds a sequence of audio measurements to the listener. The sequences use the
message format that the browser page sends (receptionist/events.py). The sequences are
written by hand, because no real call has been recorded yet.

FakeSideband replaces the OpenAI sideband connection and records each instruction. The
block_network fixture refuses every connection to a computer other than this one, so no
test can send a request to OpenAI.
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
from receptionist.server import create_app
from receptionist.settings import Settings

interruption = importlib.import_module("receptionist.listeners.interruption")

INSTRUCTION = "The caller is speaking over your reply. Stop speaking now and listen until the caller finishes. Then answer the caller's new words and each earlier caller question that you have not answered yet. Delegate to the backend each question that needs an office fact or an open appointment time."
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


# ---------------------------------------------------------------- fakes


class FakeSideband:
    """Replaces the OpenAI sideband connection. Records each appended instruction."""

    def __init__(self, fail=False):
        self.instructions = []
        self.fail = fail
        self.session = SimpleNamespace(instructions=SimpleNamespace(append=self._append))

    async def _append(self, *, content, delegation_id, event_id=None):
        if self.fail:
            raise ConnectionError("sideband closed")
        self.instructions.append({"content": content, "delegation_id": delegation_id, "event_id": event_id})


def make_call(session_id="live_test_1", sideband=None):
    return SimpleNamespace(session_id=session_id, sideband=sideband)


# ---------------------------------------------------------------- recorded measurements

# Time in milliseconds since 1 January 1970, as the page sends the time.
T0 = 1_797_000_000_000.0


def level(t, mic, reply):
    return events.audio_level(time_ms=T0 + t, mic_level=mic, reply_level=reply)


def speech(t, source, edge):
    return events.speech_edge(time_ms=T0 + t, source=source, edge=edge)


def levels(start, end, mic, reply):
    """One audio.level message every 100 milliseconds, as the page sends the levels."""
    return [level(t, mic, reply) for t in range(start, end, 100)]


# The receptionist speaks from 0 to 3000 ms. The caller speaks over the reply from 1200 ms
# to 2600 ms. The page keeps sending levels during the whole interruption.
ONE_INTERRUPTION = (
    [speech(0, "receptionist", "start")]
    + levels(0, 1200, 0.05, 0.6)
    + [speech(1200, "caller", "start")]
    + levels(1200, 2600, 0.7, 0.6)
    + [speech(2600, "caller", "end")]
    + levels(2600, 3000, 0.05, 0.5)
    + [speech(3000, "receptionist", "end")]
)

# Two replies. The caller speaks over each reply once.
TWO_INTERRUPTIONS = ONE_INTERRUPTION + [
    {**message, "time_ms": message["time_ms"] + 5000} for message in ONE_INTERRUPTION
]

# The caller speaks only while the receptionist is silent.
NO_INTERRUPTION = (
    [speech(0, "caller", "start")]
    + levels(0, 1500, 0.7, 0.0)
    + [speech(1500, "caller", "end")]
    + levels(1500, 2100, 0.05, 0.0)
    + [speech(2100, "receptionist", "start")]
    + levels(2100, 4000, 0.05, 0.6)
    + [speech(4000, "receptionist", "end")]
)

# The caller is already speaking when the reply starts. GPT-Live speaks over the caller,
# so the caller did not interrupt a reply.
REPLY_STARTS_DURING_CALLER_SPEECH = (
    [speech(0, "caller", "start")]
    + levels(0, 800, 0.7, 0.0)
    + [speech(800, "receptionist", "start")]
    + levels(800, 1500, 0.7, 0.6)
    + [speech(1500, "caller", "end")]
    + levels(1500, 2500, 0.05, 0.6)
    + [speech(2500, "receptionist", "end")]
)

# During one long reply, the caller speaks over the reply twice. Each caller speech start
# is one interruption.
TWO_INTERRUPTIONS_IN_ONE_REPLY = (
    [speech(0, "receptionist", "start")]
    + [speech(1000, "caller", "start")]
    + levels(1000, 1800, 0.7, 0.6)
    + [speech(1800, "caller", "end")]
    + levels(1800, 3000, 0.05, 0.6)
    + [speech(3000, "caller", "start")]
    + levels(3000, 3600, 0.7, 0.6)
    + [speech(3600, "caller", "end"), speech(4000, "receptionist", "end")]
)


async def play(call, messages):
    """Pass each recorded measurement to the listener, as the server does."""
    for message in messages:
        checked = events.parse_page_message(json.dumps(message))
        await interruption.on_audio_measurement(call, checked)


@pytest.fixture(autouse=True)
def fresh_listener_state():
    interruption.reset()
    yield
    interruption.reset()


# ---------------------------------------------------------------- listener tests


async def test_one_interruption_sends_one_instruction():
    sideband = FakeSideband()
    call = make_call(sideband=sideband)
    await interruption.on_call_start(call)
    await play(call, ONE_INTERRUPTION)
    assert len(sideband.instructions) == 1
    sent = sideband.instructions[0]
    assert sent["content"] == INSTRUCTION
    assert sent["delegation_id"] is None
    assert sent["event_id"] == "interruption_1"


async def test_levels_during_the_interruption_send_no_second_instruction():
    sideband = FakeSideband()
    call = make_call(sideband=sideband)
    level_count = sum(1 for message in ONE_INTERRUPTION if message["type"] == "audio.level")
    assert level_count > 20
    await play(call, ONE_INTERRUPTION)
    assert len(sideband.instructions) == 1


async def test_a_repeated_caller_start_message_sends_no_second_instruction():
    sideband = FakeSideband()
    call = make_call(sideband=sideband)
    messages = list(ONE_INTERRUPTION)
    position = messages.index(speech(1200, "caller", "start"))
    messages.insert(position + 1, speech(1250, "caller", "start"))
    await play(call, messages)
    assert len(sideband.instructions) == 1


async def test_two_interruptions_send_two_instructions():
    sideband = FakeSideband()
    call = make_call(sideband=sideband)
    await play(call, TWO_INTERRUPTIONS)
    assert [sent["event_id"] for sent in sideband.instructions] == ["interruption_1", "interruption_2"]


async def test_two_interruptions_in_one_reply_send_two_instructions():
    sideband = FakeSideband()
    call = make_call(sideband=sideband)
    await play(call, TWO_INTERRUPTIONS_IN_ONE_REPLY)
    assert len(sideband.instructions) == 2


async def test_caller_speech_during_silence_sends_no_instruction():
    sideband = FakeSideband()
    call = make_call(sideband=sideband)
    await play(call, NO_INTERRUPTION)
    assert sideband.instructions == []


async def test_a_reply_that_starts_during_caller_speech_sends_no_instruction():
    sideband = FakeSideband()
    call = make_call(sideband=sideband)
    await play(call, REPLY_STARTS_DURING_CALLER_SPEECH)
    assert sideband.instructions == []


async def test_each_call_has_its_own_state():
    first, second = FakeSideband(), FakeSideband()
    call_one = make_call("live_one", first)
    call_two = make_call("live_two", second)
    # The reply of call one starts. The caller of call two then speaks: no interruption in call two.
    await play(call_one, [speech(0, "receptionist", "start")])
    await play(call_two, [speech(100, "caller", "start")])
    await play(call_one, [speech(200, "caller", "start")])
    assert len(first.instructions) == 1
    assert second.instructions == []


async def test_call_end_removes_the_state_of_the_call():
    call = make_call(sideband=FakeSideband())
    await play(call, [speech(0, "receptionist", "start")])
    assert interruption.active_call_count() == 1
    await interruption.on_call_end(call)
    assert interruption.active_call_count() == 0


async def test_no_open_sideband_sends_nothing_and_writes_a_warning(caplog):
    call = make_call(sideband=None)
    with caplog.at_level(logging.WARNING, logger=interruption.log.name):
        await play(call, ONE_INTERRUPTION)
    assert "sideband" in caplog.text


async def test_a_failed_send_writes_an_error_and_raises_nothing(caplog):
    sideband = FakeSideband(fail=True)
    call = make_call(sideband=sideband)
    with caplog.at_level(logging.ERROR, logger=interruption.log.name):
        await play(call, ONE_INTERRUPTION)
    assert "ConnectionError" in caplog.text


async def test_the_confirmation_from_gpt_live_is_written_to_the_log(caplog):
    call = make_call(sideband=FakeSideband())
    confirmation = {"type": "session.instructions.appended", "event_id": "event_9", "client_event_id": "interruption_1"}
    other = {"type": "session.instructions.appended", "event_id": "event_10", "client_event_id": "something_else"}
    with caplog.at_level(logging.INFO, logger=interruption.log.name):
        await interruption.on_session_event(call, confirmation)
        await interruption.on_session_event(call, other)
    assert caplog.text.count("GPT-Live confirmed") == 1


# ---------------------------------------------------------------- through the real server


class FakeSidebandConnection(FakeSideband):
    """A sideband connection that also delivers session events to the server."""

    def __init__(self):
        super().__init__()
        self.queue = asyncio.Queue()
        self.session.close = self._close

    async def _close(self, event_id=None):
        await self.queue.put({"type": "session.closed", "reason": "close_requested"})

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


async def test_the_real_server_delivers_the_instruction_to_gpt_live(tmp_path):
    """The server loads receptionist/listeners/, so the interruption listener runs with the real server code."""
    (tmp_path / "web").mkdir()
    fake = FakeOpenAI()
    settings = Settings(
        openai_api_key="sk-test", live_model="gpt-live-1.1", backend_provider="openai", aws_profile="default",
        aws_region="", bedrock_backend_model="", openai_backend_model="gpt-6-luna",
        tool_adapter="placeholder.adapter", workflow_folder="placeholder/workflows",
    )
    listeners = load_listeners()
    assert "receptionist.listeners.interruption" in [module.__name__ for module in listeners]
    app = create_app(settings, client=fake, listeners=listeners, prompts_dir=tmp_path, greeting_file=tmp_path / "none.md", web_dir=tmp_path / "web")
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        response = await client.post("/api/session", json={"sdp": "offer"})
        assert response.status == 201
        await asyncio.wait_for(fake.sideband_ready.wait(), timeout=3)
        page = await client.ws_connect("/api/calls/live_test_1/page")
        for message in ONE_INTERRUPTION:
            await page.send_str(json.dumps(message))
        for _ in range(200):
            if fake.connection.instructions:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        assert fake.connection.instructions == [
            {"content": INSTRUCTION, "delegation_id": None, "event_id": "interruption_1"}
        ]
        await page.close()
    finally:
        await client.close()
