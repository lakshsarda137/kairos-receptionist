"""Tests for receptionist/listeners/transcript.py.

Each test passes hand-written transcript events to the listener, because no real call
has been recorded yet. The events use the fields of InputTranscriptDeltaEvent and
OutputTranscriptDeltaEvent in the OpenAI package: delta, start_ms, end_ms, event_id.
"""

import importlib
import json
import socket
from types import SimpleNamespace

import pytest

from receptionist.listeners import load_listeners

transcript = importlib.import_module("receptionist.listeners.transcript")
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


def make_call(session_id="live_test_1"):
    return SimpleNamespace(session_id=session_id, created_at_ms=1_797_000_000_000.0, sideband=None)


_counter = iter(range(1, 1_000_000))


def caller(text, start_ms, end_ms):
    return {"type": "session.input_transcript.delta", "event_id": f"event_{next(_counter)}", "delta": text, "start_ms": start_ms, "end_ms": end_ms}


def receptionist(text, start_ms, end_ms):
    return {"type": "session.output_transcript.delta", "event_id": f"event_{next(_counter)}", "delta": text, "start_ms": start_ms, "end_ms": end_ms}


# A short booking call. The deltas are fragments, as GPT-Live sends them.
BOOKING_CALL = [
    receptionist("Hello, Bright Smile", 0, 600),
    receptionist(" Dental. How can I help?", 600, 1500),
    caller("Hi, I'd like", 2500, 3000),
    caller(" to book a cleaning.", 3000, 3800),
    {
        "type": "session.delegation.created",
        "event_id": "event_delegation",
        "offset_ms": 3900,
        "delegation": {"id": "item_1", "type": "delegation", "target": "client"},
    },
    receptionist("Sure, one moment.", 4300, 5000),
    caller("Thanks.", 5200, 5600),
]


async def play(call, session_events):
    for event in session_events:
        await transcript.on_session_event(call, event)


# ---------------------------------------------------------------- tests


async def test_consecutive_deltas_of_one_speaker_join_into_one_entry():
    call = make_call()
    await transcript.on_call_start(call)
    await play(call, BOOKING_CALL)
    assert transcript.read_transcript(call) == [
        {"speaker": "receptionist", "text": "Hello, Bright Smile Dental. How can I help?", "start_ms": 0, "end_ms": 1500},
        {"speaker": "caller", "text": "Hi, I'd like to book a cleaning.", "start_ms": 2500, "end_ms": 3800},
        {"speaker": "receptionist", "text": "Sure, one moment.", "start_ms": 4300, "end_ms": 5000},
        {"speaker": "caller", "text": "Thanks.", "start_ms": 5200, "end_ms": 5600},
    ]


async def test_events_other_than_transcript_deltas_change_nothing():
    call = make_call()
    await play(call, [
        {"type": "session.started", "event_id": "event_a"},
        {"type": "session.commentary.appended", "event_id": "event_b", "client_event_id": "x", "start_ms": 1, "end_ms": 1},
        {"type": "session.output_audio.delta", "delta": "AAAA", "start_ms": 1, "end_ms": 2},
    ])
    assert transcript.read_transcript(call) == []


async def test_a_call_without_events_has_an_empty_transcript():
    assert transcript.read_transcript(make_call()) == []


async def test_an_empty_delta_adds_no_entry():
    call = make_call()
    await play(call, [caller("", 0, 10), receptionist("Hello.", 20, 300), caller("", 400, 410)])
    assert transcript.read_transcript(call) == [
        {"speaker": "receptionist", "text": "Hello.", "start_ms": 20, "end_ms": 300},
    ]


async def test_a_delta_after_the_other_speaker_starts_a_new_entry():
    """Deltas carry no turn marker. The order of delivery decides the entries."""
    call = make_call()
    await play(call, [caller("Tuesday", 0, 400), receptionist("Tuesday at", 500, 800), caller(" morning", 400, 700)])
    assert [entry["speaker"] for entry in transcript.read_transcript(call)] == ["caller", "receptionist", "caller"]


async def test_read_transcript_returns_a_copy():
    call = make_call()
    await play(call, BOOKING_CALL)
    copy = transcript.read_transcript(call)
    copy[0]["text"] = "changed"
    copy.append({"speaker": "caller", "text": "extra"})
    assert transcript.read_transcript(call)[0]["text"].startswith("Hello")
    assert len(transcript.read_transcript(call)) == 4


async def test_each_call_has_its_own_transcript():
    first, second = make_call("live_one"), make_call("live_two")
    await transcript.on_session_event(first, caller("I am the first caller.", 0, 500))
    await transcript.on_session_event(second, caller("I am the second caller.", 0, 500))
    assert transcript.read_transcript(first)[0]["text"] == "I am the first caller."
    assert transcript.read_transcript(second)[0]["text"] == "I am the second caller."


async def test_the_call_end_writes_the_transcript_to_the_call_log(log_folder):
    call = make_call()
    await call_log.on_call_start(call)
    await transcript.on_call_start(call)
    await play(call, BOOKING_CALL)
    await call_log.on_call_end(call)
    await transcript.on_call_end(call)
    records = [json.loads(line) for line in call_log.log_path(call).read_text().splitlines()]
    stored = [r for r in records if r["record"] == "transcript"]
    assert len(stored) == 1
    assert stored[0]["entries"] == transcript.read_transcript(call)


async def test_the_transcript_stays_readable_after_the_call_end():
    """The Delegation runner can read the transcript while the last delegation finishes."""
    call = make_call()
    await play(call, BOOKING_CALL)
    await transcript.on_call_end(call)
    assert len(transcript.read_transcript(call)) == 4


async def test_a_second_copy_of_the_module_reads_the_same_transcript(log_folder):
    """load_listeners() creates a new module object. Code that imported transcript earlier reads the same transcript."""
    modules = {module.__name__: module for module in load_listeners()}
    loaded = modules["receptionist.listeners.transcript"]
    assert loaded is not transcript
    call = make_call()
    for event in BOOKING_CALL:
        await loaded.on_session_event(call, event)
    assert transcript.read_transcript(call) == loaded.read_transcript(call)
    assert len(transcript.read_transcript(call)) == 4


async def test_late_punctuation_joins_the_earlier_entry_of_the_same_speaker():
    """GPT-Live sent "?" after the receptionist had started. The "?" starts no caller entry."""
    call = make_call()
    await play(call, [
        caller("What's your address", 0, 900),
        receptionist("214", 1200, 1400),
        caller("?", 900, 950),
        receptionist(" Maple Street, Suite 3.", 1400, 2500),
    ])
    assert [(entry["speaker"], entry["text"]) for entry in transcript.read_transcript(call)] == [
        ("caller", "What's your address?"),
        ("receptionist", "214 Maple Street, Suite 3."),
    ]


async def test_punctuation_before_any_entry_of_the_speaker_starts_an_entry():
    call = make_call()
    await play(call, [receptionist("Hello.", 0, 300), caller("?", 400, 450)])
    assert [entry["speaker"] for entry in transcript.read_transcript(call)] == ["receptionist", "caller"]
