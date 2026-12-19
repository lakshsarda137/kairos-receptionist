"""Tests for receptionist/typed_text.py: the caller types a message in place of speech.

The tests run the real server code and the real listeners with a fake OpenAI client. The
block_network fixture refuses every connection to a computer other than this one, so no
test can send a request to OpenAI.
"""

import asyncio
import base64
import importlib
import json
import socket
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from receptionist import events, typed_text
from receptionist.listeners import load_listeners
from receptionist.pending_writes import RUN, WAIT, PendingWrites
from receptionist.server import STATE, create_app
from receptionist.settings import Settings

delegation = importlib.import_module("receptionist.listeners.delegation")
transcript = importlib.import_module("receptionist.listeners.transcript")
call_log = importlib.import_module("receptionist.listeners.call_log")

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
T0 = 1_797_000_000_000.0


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
def fake_speech(monkeypatch):
    """Replace Piper, so no test needs a voice file. Each speech lasts 1 second."""
    monkeypatch.setattr(typed_text.speech, "make_speech", lambda text, language: (f"speech of: {text}".encode(), 1.0))


# ---------------------------------------------------------------- fakes


class FakeConnection:
    """Replaces the sideband connection. Records each append in the order of sending."""

    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail
        self.queue = asyncio.Queue()
        self.session = SimpleNamespace(
            close=self._close,
            instructions=SimpleNamespace(append=self._recorder("instructions")),
            thinking=SimpleNamespace(append=self._recorder("thinking")),
            commentary=SimpleNamespace(append=self._recorder("commentary")),
        )

    def _recorder(self, kind):
        async def append(*, content, delegation_id, event_id=None):
            if self.fail:
                raise ConnectionError("sideband closed")
            self.sent.append({"kind": kind, "content": content, "delegation_id": delegation_id, "event_id": event_id})

        return append

    async def _close(self, event_id=None):
        await self.queue.put({"type": "session.closed", "reason": "close_requested"})

    def typed(self):
        return [item for item in self.sent if (item["event_id"] or "").startswith("typed_")]

    def __aiter__(self):
        return self

    async def __anext__(self):
        event = await self.queue.get()
        return SimpleNamespace(to_dict=lambda event=event: dict(event))


class FakeOpenAI:
    """Replaces openai.AsyncOpenAI for the server. Sends no request over the network."""

    def __init__(self):
        self.connection = FakeConnection()
        self.live = SimpleNamespace(create=self._create, sideband=SimpleNamespace(connect=self._connect))

    async def _create(self, *, session, transport):
        return SimpleNamespace(session=SimpleNamespace(id="live_test_1"), transport=SimpleNamespace(sdp="answer"))

    def _connect(self, *, session_id):
        owner = self

        class Manager:
            async def __aenter__(self):
                return owner.connection

            async def __aexit__(self, *exc):
                return False

        return Manager()


async def wait_for(condition, timeout=2.0):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.fixture
async def running_call(tmp_path):
    """A call on the real server with the real listeners. Gives the page socket, the Call object and the fake connection."""
    (tmp_path / "web").mkdir()
    fake = FakeOpenAI()
    settings = Settings(
        openai_api_key="sk-test", live_model="gpt-live-1.1", backend_provider="openai", aws_profile="default",
        aws_region="", bedrock_backend_model="", openai_backend_model="gpt-6-luna", sector="dental",
    )
    app = create_app(
        settings, client=fake, listeners=load_listeners(), prompts_dir=tmp_path,
        greeting_file=tmp_path / "none.md", web_dir=tmp_path / "web",
    )
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        assert (await client.post("/api/session", json={"sdp": "offer"})).status == 201
        call = app[STATE]["calls"]["live_test_1"]
        await asyncio.wait_for(call.sideband_ready.wait(), timeout=3)
        page = await client.ws_connect("/api/calls/live_test_1/page")
        yield SimpleNamespace(page=page, call=call, connection=fake.connection)
        await page.close()
    finally:
        await client.close()


def typed_message(text, time_ms=T0):
    return {"type": "caller.text", "time_ms": time_ms, "text": text}


def speech(source, edge, time_ms=T0):
    return events.speech_edge(time_ms=time_ms, source=source, edge=edge)


async def type_as_the_page(page, text, time_ms=T0):
    await page.send_str(json.dumps(typed_message(text, time_ms)))


async def page_gets_the_speech(running_call):
    message = await running_call.page.receive_json(timeout=2)
    assert message["type"] == "caller.speech"
    return message


def receptionist_says(text):
    return {"type": "session.output_transcript.delta", "delta": text, "start_ms": 0, "end_ms": 500}


def log_records(call):
    return [json.loads(line) for line in call_log.log_path(call).read_text().splitlines()]


# ---------------------------------------------------------------- the message format


def test_a_typed_message_is_accepted_with_single_spaces():
    message = events.parse_page_message(json.dumps(typed_message("  Hi,\n  I need   a cleaning ")))
    assert message == {"type": "caller.text", "time_ms": T0, "text": "Hi, I need a cleaning"}


@pytest.mark.parametrize("text", ["", "   \n ", None, 7, ["yes"], "a" * (events.MAX_CALLER_TEXT_CHARACTERS + 1)])
def test_a_typed_message_without_usable_text_is_refused(text):
    with pytest.raises(events.PageMessageError):
        events.parse_page_message(json.dumps(typed_message(text)))


# ---------------------------------------------------------------- GPT-Live


async def test_the_page_gets_the_speech_and_gpt_live_gets_no_message_about_typed_text(running_call):
    await type_as_the_page(running_call.page, "What are your hours?")
    message = await page_gets_the_speech(running_call)
    assert base64.b64decode(message["wav"]) == b"speech of: What are your hours?"
    assert running_call.connection.typed() == []


async def test_the_transcript_has_the_typed_text_and_not_the_text_that_gpt_live_heard(running_call):
    await type_as_the_page(running_call.page, "Maria Gonzalez")
    await page_gets_the_speech(running_call)
    await running_call.connection.queue.put(
        {"type": "session.input_transcript.delta", "delta": " Maria Gonzales", "start_ms": 100, "end_ms": 200}
    )
    await wait_for(lambda: any(record["record"] == "typed_speech_heard" for record in log_records(running_call.call)))
    assert [entry["text"] for entry in transcript.read_transcript(running_call.call)] == ["Maria Gonzalez"]


# ---------------------------------------------------------------- caller speech everywhere


async def test_the_backend_gets_typed_text_as_caller_speech(running_call):
    await running_call.connection.queue.put(receptionist_says("Hello. How can I help?"))
    await wait_for(lambda: transcript.read_transcript(running_call.call))
    await type_as_the_page(running_call.page, "I need a cleaning")
    await page_gets_the_speech(running_call)
    conversation = delegation.build_conversation(transcript.read_transcript(running_call.call))
    assert [(message.role, message.text) for message in conversation] == [("user", "I need a cleaning")]


async def test_typed_text_after_spoken_text_keeps_a_space_between_the_words(running_call):
    await running_call.connection.queue.put(
        {"type": "session.input_transcript.delta", "delta": " I need", "start_ms": 100, "end_ms": 200}
    )
    await wait_for(lambda: transcript.read_transcript(running_call.call))
    await type_as_the_page(running_call.page, "a cleaning")
    await page_gets_the_speech(running_call)
    assert [entry["text"] for entry in transcript.read_transcript(running_call.call)] == ["I need a cleaning"]


@pytest.mark.parametrize("reply, action", [("yes", RUN), ("what time is it?", WAIT)])
async def test_a_typed_reply_goes_through_the_yes_check(running_call, reply, action):
    """A typed "yes" after the reading of the details lets the booking run. A typed question does not."""
    call, writes, details = running_call.call, PendingWrites(), {"slot_id": "s1"}
    await type_as_the_page(running_call.page, "Tuesday at nine")
    await page_gets_the_speech(running_call)
    stored = writes.check("book_appointment", details, "item_1", transcript.read_transcript(call))
    writes.question_sent(stored.write, transcript.read_transcript(call))
    await running_call.connection.queue.put(receptionist_says("Tuesday at nine. Shall I book it?"))
    await wait_for(lambda: len(transcript.read_transcript(call)) == 2)
    assert writes.check("book_appointment", details, "item_2", transcript.read_transcript(call)).action == WAIT
    await type_as_the_page(running_call.page, reply)
    await page_gets_the_speech(running_call)
    assert writes.check("book_appointment", details, "item_3", transcript.read_transcript(call)).action == action


async def test_the_call_log_has_the_typed_text_as_a_caller_transcript_event(running_call):
    """The replay reads the same record type for spoken text and for typed text."""
    await type_as_the_page(running_call.page, "Hello there")
    await page_gets_the_speech(running_call)
    saved = [
        record["event"] for record in log_records(running_call.call)
        if record["record"] == "session_event" and record["event"]["type"] == "session.input_transcript.delta"
    ]
    [event] = saved
    assert (event["event_id"], event["delta"], event["typed"]) == ("typed_1", " Hello there", True)
    assert event["end_ms"] - event["start_ms"] == 1000
    measurements = [record["measurement"]["type"] for record in log_records(running_call.call) if record["record"] == "audio_measurement"]
    assert "caller.text" not in measurements


# ---------------------------------------------------------------- errors


async def test_failed_speech_writes_an_error_without_the_text_and_keeps_the_call(running_call, caplog, monkeypatch):
    def fail(text, language):
        raise OSError("no voice file")

    with monkeypatch.context() as changes:
        changes.setattr(typed_text.speech, "make_speech", fail)
        await type_as_the_page(running_call.page, "my secret")
        assert (await running_call.page.receive_json(timeout=2))["type"] == "caller.speech_failed"
    assert "OSError" in caplog.text and "my secret" not in caplog.text
    assert transcript.read_transcript(running_call.call) == []
    await type_as_the_page(running_call.page, "Hello")
    await page_gets_the_speech(running_call)
