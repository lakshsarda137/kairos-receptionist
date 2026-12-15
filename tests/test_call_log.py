"""Tests for receptionist/listeners/call_log.py.

Each test passes hand-written session events and audio measurements to the listener,
because no real call has been recorded yet. The events use the fields of the event types
in the OpenAI package (openai/types/live). The measurements use the page message format
in receptionist/events.py.

Every test writes the log files to tmp_path. The log_folder fixture sets
call_log.LOG_FOLDER, so no test writes to the saved_calls/ folder of the project.
"""

import importlib
import json
import logging
import socket
from types import SimpleNamespace

import pytest

from receptionist import events
from receptionist.settings import PROJECT_FOLDER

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


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(call_log, "_now_ms", fake)
    return fake


def make_call(session_id="live_test_1"):
    return SimpleNamespace(session_id=session_id, created_at_ms=1_797_000_000_000.0, sideband=None)


def read_records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# ---------------------------------------------------------------- recorded events and measurements

T0 = 1_797_000_000_000.0

SESSION_EVENTS = [
    {"type": "session.started", "event_id": "event_1"},
    {"type": "session.input_transcript.delta", "event_id": "event_2", "delta": "I need a cleaning", "start_ms": 900, "end_ms": 1400},
    {
        "type": "session.delegation.created",
        "event_id": "event_3",
        "offset_ms": 1500,
        "delegation": {"id": "item_9tA2bF3h7K9m2P5q8R1s4", "type": "delegation", "target": "client"},
    },
    {"type": "session.output_transcript.delta", "event_id": "event_4", "delta": "One moment.", "start_ms": 2100, "end_ms": 2600},
    {"type": "session.commentary.appended", "event_id": "event_5", "client_event_id": "result_1", "start_ms": 3200, "end_ms": 3200},
]

MEASUREMENTS = [
    events.speech_edge(time_ms=T0 + 900, source="caller", edge="start"),
    events.audio_level(time_ms=T0 + 1000, mic_level=0.6, reply_level=0.0),
    events.speech_edge(time_ms=T0 + 1500, source="caller", edge="end"),
    events.speech_edge(time_ms=T0 + 2100, source="receptionist", edge="start"),
    events.audio_level(time_ms=T0 + 2200, mic_level=0.02, reply_level=0.5),
]


# ---------------------------------------------------------------- tests


async def test_one_call_writes_one_file_with_every_event_and_every_measurement(log_folder, clock):
    call = make_call()
    await call_log.on_call_start(call)
    for event, measurement in zip(SESSION_EVENTS, MEASUREMENTS):
        await call_log.on_session_event(call, event)
        await call_log.on_audio_measurement(call, measurement)
    await call_log.on_call_end(call)

    files = list(log_folder.iterdir())
    assert len(files) == 1
    records = read_records(files[0])
    assert records[0]["record"] == "call_start"
    assert records[0]["session_id"] == "live_test_1"
    assert records[-1]["record"] == "call_end"
    assert [r["event"] for r in records if r["record"] == "session_event"] == SESSION_EVENTS
    assert [r["measurement"] for r in records if r["record"] == "audio_measurement"] == MEASUREMENTS
    assert len(records) == 2 + len(SESSION_EVENTS) + len(MEASUREMENTS)


async def test_each_record_has_the_server_receive_time(log_folder, clock):
    call = make_call()
    clock.now = 1000.0
    await call_log.on_call_start(call)
    clock.now = 1250.5
    await call_log.on_session_event(call, SESSION_EVENTS[0])
    clock.now = 1300.0
    await call_log.on_audio_measurement(call, MEASUREMENTS[0])
    clock.now = 2000.0
    await call_log.on_call_end(call)

    records = read_records(call_log.log_path(call))
    assert [r["server_time_ms"] for r in records] == [1000.0, 1250.5, 1300.0, 2000.0]
    # The page time of a measurement stays in the measurement.
    assert records[2]["measurement"]["time_ms"] == T0 + 900


async def test_the_log_file_is_in_the_log_folder_and_has_the_session_id_in_its_name(log_folder, clock):
    call = make_call("live_abc123")
    await call_log.on_call_start(call)
    path = call_log.log_path(call)
    assert path.parent == log_folder
    assert path.suffix == ".jsonl"
    assert "live_abc123" in path.name


async def test_a_session_id_with_path_characters_cannot_write_outside_the_log_folder(log_folder, clock):
    call = make_call("../../outside")
    await call_log.on_call_start(call)
    path = call_log.log_path(call)
    assert path.parent == log_folder
    assert path.exists()


async def test_two_calls_write_two_files(log_folder, clock):
    first, second = make_call("live_one"), make_call("live_two")
    await call_log.on_call_start(first)
    await call_log.on_call_start(second)
    await call_log.on_session_event(first, SESSION_EVENTS[0])
    await call_log.on_session_event(second, SESSION_EVENTS[1])
    await call_log.on_call_end(first)
    await call_log.on_call_end(second)
    assert len(list(log_folder.iterdir())) == 2
    first_events = [r["event"] for r in read_records(call_log.log_path(first)) if r["record"] == "session_event"]
    second_events = [r["event"] for r in read_records(call_log.log_path(second)) if r["record"] == "session_event"]
    assert first_events == [SESSION_EVENTS[0]]
    assert second_events == [SESSION_EVENTS[1]]


async def test_audio_data_in_an_event_is_replaced_by_its_length(log_folder, clock):
    """A reflected audio event holds base64 audio. The log keeps the event and the length of the audio text."""
    call = make_call()
    await call_log.on_call_start(call)
    audio_event = {"type": "session.output_audio.delta", "delta": "A" * 6400, "start_ms": 2100, "end_ms": 2200}
    await call_log.on_session_event(call, audio_event)
    records = read_records(call_log.log_path(call))
    logged = records[1]["event"]
    assert "delta" not in logged
    assert logged["delta_characters"] == 6400
    assert logged["start_ms"] == 2100
    # The listener does not change the event that the other listeners get.
    assert audio_event["delta"] == "A" * 6400


async def test_another_listener_writes_a_record_with_write_record(log_folder, clock):
    call = make_call()
    await call_log.on_call_start(call)
    clock.now = 5000.0
    assert call_log.write_record(call, "reply_delay", turn=1, reply_delay_ms=600.0) is True
    records = read_records(call_log.log_path(call))
    assert records[-1] == {"server_time_ms": 5000.0, "record": "reply_delay", "turn": 1, "reply_delay_ms": 600.0}


async def test_write_record_after_the_call_end_appends_to_the_same_file(log_folder, clock):
    """Listeners after call_log in name order run their on_call_end after call_log, and can still write."""
    call = make_call()
    await call_log.on_call_start(call)
    await call_log.on_call_end(call)
    assert call_log.write_record(call, "turn_delay", turn=2) is True
    records = read_records(call_log.log_path(call))
    assert [r["record"] for r in records] == ["call_start", "call_end", "turn_delay"]


async def test_write_record_for_a_call_without_a_log_file_writes_nothing(log_folder, clock):
    call = make_call()
    assert call_log.write_record(call, "reply_delay", turn=1) is False
    assert not log_folder.exists() or list(log_folder.iterdir()) == []


async def test_a_folder_that_cannot_be_created_writes_an_error_and_raises_nothing(tmp_path, monkeypatch, caplog, clock):
    blocker = tmp_path / "a_file"
    blocker.write_text("not a folder")
    monkeypatch.setattr(call_log, "LOG_FOLDER", blocker / "logs")
    call = make_call()
    with caplog.at_level(logging.ERROR, logger=call_log.log.name):
        await call_log.on_call_start(call)
        await call_log.on_session_event(call, SESSION_EVENTS[0])
    assert "log file" in caplog.text
    assert call_log.write_record(call, "reply_delay", turn=1) is False


def test_the_default_log_folder_is_logs_in_the_project_folder(monkeypatch):
    monkeypatch.delenv("RECEPTIONIST_LOG_FOLDER", raising=False)
    fresh = importlib.reload(importlib.import_module("receptionist.listeners.call_log"))
    try:
        assert fresh.LOG_FOLDER == PROJECT_FOLDER / "saved_calls"
    finally:
        importlib.reload(fresh)


def test_the_environment_variable_sets_the_log_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("RECEPTIONIST_LOG_FOLDER", str(tmp_path / "other"))
    fresh = importlib.reload(importlib.import_module("receptionist.listeners.call_log"))
    try:
        assert fresh.LOG_FOLDER == tmp_path / "other"
    finally:
        monkeypatch.delenv("RECEPTIONIST_LOG_FOLDER")
        importlib.reload(fresh)
