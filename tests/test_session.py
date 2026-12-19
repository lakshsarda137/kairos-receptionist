"""Tests for the Voice session server.

The tests replace the OpenAI client with FakeOpenAI. FakeOpenAI records each request and
returns made-up answers. The block_network fixture refuses every network connection to a
computer other than this one, so no test can send a request to OpenAI.
"""

import asyncio
import json
import socket
import time
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from receptionist import events
from receptionist.listeners import load_listeners
from receptionist.server import create_app
from receptionist.session import ACKNOWLEDGEMENT_DELAY_MS, build_session_config, read_instructions
from receptionist.settings import Settings

SECRET_KEY = "sk-test-SECRET-123456"
OFFER_SDP = "v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=offer\r\n"
ANSWER_SDP = "v=0\r\no=- 3 4 IN IP4 127.0.0.1\r\ns=answer\r\n"
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}


# ---------------------------------------------------------------- network block


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    """Refuse every connection and every name lookup for a computer other than this one."""
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def host_of(address):
        return address[0] if isinstance(address, tuple) else address

    def guarded_connect(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6) and host_of(address) not in LOCAL_HOSTS:
            raise ConnectionRefusedError(f"Test network block: connection to {address} refused")
        return real_connect(sock, address)

    def guarded_connect_ex(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6) and host_of(address) not in LOCAL_HOSTS:
            raise ConnectionRefusedError(f"Test network block: connection to {address} refused")
        return real_connect_ex(sock, address)

    def guarded_getaddrinfo(host, *args, **kwargs):
        if host not in LOCAL_HOSTS and host is not None:
            raise socket.gaierror(f"Test network block: name lookup for {host} refused")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)


async def test_network_block_refuses_openai():
    loop = asyncio.get_running_loop()
    with pytest.raises(OSError):
        await loop.getaddrinfo("api.openai.com", 443)
    with pytest.raises(OSError):
        socket.create_connection(("162.159.140.245", 443), timeout=1)


# ---------------------------------------------------------------- fake OpenAI client


class FakeSidebandConnection:
    """Replaces the OpenAI sideband connection. The test pushes session events into a queue."""

    def __init__(self, owner):
        self.owner = owner
        self.queue = asyncio.Queue()
        self.sent = []
        self.session = SimpleNamespace(close=self._close)

    async def _close(self, event_id=None):
        self.sent.append({"type": "session.close"})
        await self.queue.put({"type": "session.closed", "event_id": "event_closed", "reason": "close_requested"})

    def __aiter__(self):
        return self

    async def __anext__(self):
        event = await self.queue.get()
        if event is None:
            raise StopAsyncIteration
        # The real SDK returns model objects with to_dict(). The fake does the same.
        return SimpleNamespace(to_dict=lambda event=event: dict(event))


class FakeSidebandManager:
    def __init__(self, owner, session_id):
        self.owner = owner
        self.session_id = session_id

    async def __aenter__(self):
        self.owner.sideband_opened_at = time.monotonic()
        self.owner.sideband_session_ids.append(self.session_id)
        self.owner.connection = FakeSidebandConnection(self.owner)
        for event in self.owner.events_on_attach:
            await self.owner.connection.queue.put(event)
        self.owner.sideband_ready.set()
        return self.owner.connection

    async def __aexit__(self, *exc):
        return False


class FakeOpenAI:
    """Replaces openai.AsyncOpenAI. Records each request. Sends no request over the network."""

    def __init__(self, events_on_attach=(), create_error=None):
        self.events_on_attach = list(events_on_attach)
        self.create_error = create_error
        self.create_calls = []
        self.created_at = None
        self.sideband_opened_at = None
        self.sideband_session_ids = []
        self.sideband_ready = asyncio.Event()
        self.connection = None
        self.live = SimpleNamespace(
            create=self._create,
            sideband=SimpleNamespace(connect=self._connect),
        )

    async def _create(self, *, session, transport):
        self.create_calls.append({"session": session, "transport": transport})
        if self.create_error:
            raise self.create_error
        self.created_at = time.monotonic()
        return SimpleNamespace(
            session=SimpleNamespace(id="live_test_1"),
            transport=SimpleNamespace(type="webrtc", sdp=ANSWER_SDP),
        )

    def _connect(self, *, session_id):
        return FakeSidebandManager(self, session_id)


def test_fake_client_matches_the_real_openai_package():
    """The fake must have the same method names and arguments as the real package.

    Building AsyncOpenAI sends no request. The network block would refuse a request.
    """
    import inspect

    import websockets  # noqa: F401  The sideband code of the OpenAI package imports websockets.
    from openai import AsyncOpenAI

    real = AsyncOpenAI(api_key="sk-not-used")
    assert {"session", "transport"} <= set(inspect.signature(real.live.create).parameters)
    assert "session_id" in inspect.signature(real.live.sideband.connect).parameters
    manager = real.live.sideband.connect(session_id="live_test_1")
    assert hasattr(manager, "__aenter__") and hasattr(manager, "__aexit__")


# ---------------------------------------------------------------- fixtures


def make_settings():
    return Settings(
        openai_api_key=SECRET_KEY,
        live_model="gpt-live-1.1",
        backend_provider="openai",
        aws_profile="default",
        aws_region="us-east-1",
        bedrock_backend_model="",
        openai_backend_model="gpt-6-luna",
        sector="dental",
        live_voice="marin",
    )


@pytest.fixture
def project(tmp_path):
    """A temporary project folder with prompts, a greeting, web files and one recording listener."""
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "personality.md").write_text("Be warm and brisk.")
    (prompts / "rules.md").write_text("Interruption policy: stop speaking.")
    (prompts / "notes.txt").write_text("This file is not markdown and is ignored.")
    greeting = tmp_path / "greeting.md"
    greeting.write_text("Greet the caller now.")
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<!DOCTYPE html><title>page</title>")
    (web / "app.js").write_text("console.log('app');")
    (web / "style.css").write_text("body {}")
    listeners = tmp_path / "listeners"
    listeners.mkdir()
    (listeners / "__init__.py").write_text("")
    (listeners / "recorder.py").write_text(
        "RECORD = []\n"
        "def on_call_start(call):\n"
        "    RECORD.append(('start', call.session_id))\n"
        "async def on_session_event(call, event):\n"
        "    RECORD.append(('event', event['type']))\n"
        "def on_audio_measurement(call, measurement):\n"
        "    RECORD.append(('audio', measurement['type']))\n"
        "async def on_call_end(call):\n"
        "    RECORD.append(('end', call.session_id))\n"
    )
    (listeners / "_private.py").write_text("raise RuntimeError('a file that starts with _ is not loaded')\n")
    return SimpleNamespace(root=tmp_path, prompts=prompts, greeting=greeting, web=web, listeners=listeners)


async def start_server(project, fake, max_call_seconds=600, listener_modules=None):
    if listener_modules is None:
        listener_modules = load_listeners(project.listeners)
    app = create_app(
        make_settings(),
        client=fake,
        listeners=listener_modules,
        prompts_dir=project.prompts,
        greeting_file=project.greeting,
        web_dir=project.web,
        max_call_seconds=max_call_seconds,
    )
    client = TestClient(TestServer(app))
    await client.start_server()
    return client, listener_modules


async def post_offer(client):
    return await client.post("/api/session", json={"sdp": OFFER_SDP})


def recorder(listener_modules):
    return next(module for module in listener_modules if module.__name__.endswith("recorder")).RECORD


async def wait_for(condition, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


# ---------------------------------------------------------------- session settings


def test_instructions_contain_every_markdown_file_in_prompts(project):
    text = read_instructions(project.prompts)
    assert "Be warm and brisk." in text
    assert "Interruption policy: stop speaking." in text
    assert "not markdown" not in text


def test_session_config_selects_client_delegation_and_greeting(project):
    config = build_session_config("gpt-live-1.1", project.prompts, project.greeting)
    assert config["model"] == "gpt-live-1.1"
    assert config["delegation"] == {"type": "client", "acknowledgement_delay_ms": ACKNOWLEDGEMENT_DELAY_MS}
    assert 0 <= ACKNOWLEDGEMENT_DELAY_MS <= 800
    assert config["input"] == [
        {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "Greet the caller now."}]}
    ]
    assert "Be warm and brisk." in config["instructions"]
    assert "Greet the caller now." not in config["instructions"]


def test_session_config_without_greeting_file_has_no_startup_message(project):
    config = build_session_config("gpt-live-1.1", project.prompts, project.root / "missing.md")
    assert "input" not in config


def test_session_config_has_the_voice_in_audio_output(project):
    config = build_session_config("gpt-live-1.1", project.prompts, project.greeting, voice="marin")
    assert config["audio"] == {"output": {"voice": "marin"}}


def test_session_config_without_a_voice_has_no_audio_field(project):
    """OpenAI then uses the default voice."""
    assert "audio" not in build_session_config("gpt-live-1.1", project.prompts, project.greeting)


# ---------------------------------------------------------------- session creation


async def test_server_returns_a_session_to_a_test_client(project):
    fake = FakeOpenAI()
    client, _ = await start_server(project, fake)
    try:
        response = await post_offer(client)
        assert response.status == 201
        body = await response.json()
        assert body == {"session_id": "live_test_1", "sdp": ANSWER_SDP}
        assert len(fake.create_calls) == 1
        call = fake.create_calls[0]
        assert call["transport"] == {"type": "webrtc", "sdp": OFFER_SDP}
        assert call["session"]["model"] == "gpt-live-1.1"
        assert call["session"]["audio"]["output"]["voice"] == "marin"
        assert call["session"]["delegation"]["type"] == "client"
    finally:
        await client.close()


async def test_server_opens_the_sideband_within_3_seconds(project):
    fake = FakeOpenAI()
    client, _ = await start_server(project, fake)
    try:
        await post_offer(client)
        await asyncio.wait_for(fake.sideband_ready.wait(), timeout=3)
        assert fake.sideband_session_ids == ["live_test_1"]
        assert fake.sideband_opened_at - fake.created_at < 3.0
    finally:
        await client.close()


async def test_post_without_json_content_type_creates_no_session(project):
    fake = FakeOpenAI()
    client, _ = await start_server(project, fake)
    try:
        response = await client.post("/api/session", data=json.dumps({"sdp": OFFER_SDP}), headers={"Content-Type": "text/plain"})
        assert response.status == 415
        response = await client.post("/api/session", json={"no_sdp": 1})
        assert response.status == 400
        assert fake.create_calls == []
    finally:
        await client.close()


# ---------------------------------------------------------------- listeners


async def test_a_test_listener_gets_each_session_event(project):
    session_events = [
        {"type": "session.started", "event_id": "e1", "session": {"id": "live_test_1"}},
        {"type": "session.input_transcript.delta", "event_id": "e2", "delta": "Hi", "start_ms": 0, "end_ms": 300},
        {"type": "session.output_transcript.delta", "event_id": "e3", "delta": "Hello", "start_ms": 400, "end_ms": 900},
        {"type": "session.delegation.created", "event_id": "e4", "offset_ms": 1000, "delegation": {"id": "item_1", "type": "delegation", "target": "client"}},
        {"type": "session.closed", "event_id": "e5", "reason": "close_requested"},
    ]
    fake = FakeOpenAI(events_on_attach=session_events)
    client, modules = await start_server(project, fake)
    try:
        await post_offer(client)
        record = recorder(modules)
        await wait_for(lambda: ("end", "live_test_1") in record)
        assert record == [
            ("start", "live_test_1"),
            ("event", "session.started"),
            ("event", "session.input_transcript.delta"),
            ("event", "session.output_transcript.delta"),
            ("event", "session.delegation.created"),
            ("event", "session.closed"),
            ("end", "live_test_1"),
        ]
    finally:
        await client.close()


async def test_a_test_listener_gets_each_audio_measurement(project):
    fake = FakeOpenAI()
    client, modules = await start_server(project, fake)
    try:
        await post_offer(client)
        socket_to_page = await client.ws_connect("/api/calls/live_test_1/page")
        await socket_to_page.send_str(json.dumps(events.audio_level(time_ms=1000.0, mic_level=0.4, reply_level=0.0)))
        await socket_to_page.send_str(json.dumps(events.speech_edge(time_ms=1100.0, source="caller", edge="end")))
        record = recorder(modules)
        await wait_for(lambda: record.count(("audio", "audio.speech")) == 1)
        assert ("audio", "audio.level") in record
        await socket_to_page.close()
    finally:
        await client.close()


async def test_server_sends_turn_delays_to_the_page(project):
    (project.listeners / "delay_sender.py").write_text(
        "from receptionist import events\n"
        "async def on_audio_measurement(call, measurement):\n"
        "    if measurement['type'] == 'audio.speech':\n"
        "        await call.send_to_page(events.turn_delay(turn=1, reply_delay_ms=640.0, tool_delay_ms=None))\n"
    )
    fake = FakeOpenAI()
    client, _ = await start_server(project, fake)
    try:
        await post_offer(client)
        socket_to_page = await client.ws_connect("/api/calls/live_test_1/page")
        await socket_to_page.send_str(json.dumps(events.speech_edge(time_ms=5.0, source="caller", edge="start")))
        message = await asyncio.wait_for(socket_to_page.receive_json(), timeout=2)
        assert message == {"type": "turn.delay", "turn": 1, "reply_delay_ms": 640.0, "tool_delay_ms": None, "answer_ms": None}
        await socket_to_page.close()
    finally:
        await client.close()


def test_load_listeners_skips_underscore_files_and_loads_others(project):
    modules = load_listeners(project.listeners)
    names = [module.__name__.rsplit(".", 1)[-1] for module in modules]
    assert names == ["recorder"]


async def test_a_failing_listener_does_not_stop_other_listeners(project):
    (project.listeners / "aaa_broken.py").write_text(
        "def on_session_event(call, event):\n    raise ValueError('broken listener')\n"
    )
    fake = FakeOpenAI(events_on_attach=[{"type": "session.started", "event_id": "e1"}])
    client, modules = await start_server(project, fake)
    try:
        await post_offer(client)
        record = recorder(modules)
        await wait_for(lambda: ("event", "session.started") in record)
    finally:
        await client.close()


def test_page_message_validation():
    good = events.parse_page_message(json.dumps(events.audio_level(time_ms=1.0, mic_level=0.5, reply_level=0.25)))
    assert good == {"type": "audio.level", "time_ms": 1.0, "mic_level": 0.5, "reply_level": 0.25}
    for bad in [
        "not json",
        json.dumps({"type": "unknown"}),
        json.dumps({"type": "audio.level", "time_ms": 1.0, "mic_level": 2.0, "reply_level": 0.0}),
        json.dumps({"type": "audio.speech", "time_ms": 1.0, "source": "dog", "edge": "start"}),
        json.dumps({"type": "audio.speech", "time_ms": "soon", "source": "caller", "edge": "start"}),
    ]:
        with pytest.raises(events.PageMessageError):
            events.parse_page_message(bad)


# ---------------------------------------------------------------- end of a call


async def test_closing_the_page_socket_closes_the_session(project):
    fake = FakeOpenAI()
    client, modules = await start_server(project, fake)
    try:
        await post_offer(client)
        await asyncio.wait_for(fake.sideband_ready.wait(), timeout=3)
        socket_to_page = await client.ws_connect("/api/calls/live_test_1/page")
        await socket_to_page.close()
        record = recorder(modules)
        await wait_for(lambda: ("end", "live_test_1") in record)
        assert {"type": "session.close"} in fake.connection.sent
    finally:
        await client.close()


async def test_a_call_longer_than_the_limit_is_closed(project):
    fake = FakeOpenAI()
    client, modules = await start_server(project, fake, max_call_seconds=0.2)
    try:
        await post_offer(client)
        record = recorder(modules)
        await wait_for(lambda: ("end", "live_test_1") in record)
        assert {"type": "session.close"} in fake.connection.sent
    finally:
        await client.close()


async def test_page_socket_for_an_unknown_session_is_refused(project):
    client, _ = await start_server(project, FakeOpenAI())
    try:
        socket_to_page = await client.ws_connect("/api/calls/live_unknown/page")
        message = await socket_to_page.receive()
        assert socket_to_page.closed or message.type.name in ("CLOSE", "CLOSED")
    finally:
        await client.close()


# ---------------------------------------------------------------- API key


async def test_no_response_to_the_page_contains_the_api_key(project):
    (project.listeners / "delay_sender.py").write_text(
        "from receptionist import events\n"
        "async def on_audio_measurement(call, measurement):\n"
        "    await call.send_to_page(events.turn_delay(turn=1, reply_delay_ms=1.0, tool_delay_ms=2.0))\n"
    )
    fake = FakeOpenAI()
    client, _ = await start_server(project, fake)
    texts = []
    try:
        for path in ("/", "/app.js", "/style.css", "/missing"):
            response = await client.get(path)
            texts.append(await response.text())
        texts.append(await (await post_offer(client)).text())
        socket_to_page = await client.ws_connect("/api/calls/live_test_1/page")
        await socket_to_page.send_str(json.dumps(events.audio_level(time_ms=1.0, mic_level=0.1, reply_level=0.1)))
        texts.append(json.dumps(await asyncio.wait_for(socket_to_page.receive_json(), timeout=2)))
        await socket_to_page.close()
    finally:
        await client.close()

    failing = FakeOpenAI(create_error=RuntimeError(f"Incorrect API key provided: {SECRET_KEY}"))
    client, _ = await start_server(project, failing)
    try:
        response = await post_offer(client)
        assert response.status == 502
        texts.append(await response.text())
    finally:
        await client.close()

    assert "<title>page</title>" in texts[0]
    assert len(texts) == 7
    for text in texts:
        assert SECRET_KEY not in text
        assert "sk-" not in text


async def test_close_session_on_a_closed_sideband_raises_nothing(caplog):
    """GPT-Live can close the sideband before the page socket closes. Sending session.close then fails."""
    from receptionist.sideband import Call

    class ClosedSession:
        async def close(self):
            raise ConnectionError("sent 1000 (OK); no close frame received")

    call = Call("live_test", [])
    call.sideband = SimpleNamespace(session=ClosedSession())
    call.sideband_ready.set()
    with caplog.at_level("INFO"):
        await call.close_session()
    assert "session.close was not sent, because the sideband is closed (ConnectionError)" in caplog.text
