"""Tests for the office facts listener (receptionist/listeners/office_facts.py).

The listener calls the office facts tool at session.started and sends the result to GPT-Live
with session.thinking.append. The fake connection records each message.
"""

import importlib
from datetime import datetime
from types import SimpleNamespace

import pytest

from receptionist import clock
from receptionist.sideband import Call
from receptionist.tool_text import MAX_CONTENT_CHARACTERS
from receptionist.tools import READ, WRITE, Tool, ToolSet, load_tools

office_facts = importlib.import_module("receptionist.listeners.office_facts")
call_log = importlib.import_module("receptionist.listeners.call_log")

NOW = datetime(2026, 12, 14, 7, 0)
STARTED = {"type": "session.started", "event_id": "event_1", "session": {"id": "live_test"}}


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: NOW)


@pytest.fixture(autouse=True)
def log_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(call_log, "LOG_FOLDER", tmp_path / "logs")


class FakeConnection:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail
        self.session = SimpleNamespace(thinking=SimpleNamespace(append=self._thinking))

    async def _thinking(self, *, content, delegation_id, event_id=None):
        if self.fail:
            raise ConnectionError("closed")
        self.sent.append({"content": content, "delegation_id": delegation_id, "event_id": event_id})


def office_tool(output, access=READ):
    return Tool(
        name=office_facts.OFFICE_FACTS_TOOL, description="Office facts.",
        parameters={"type": "object", "properties": {}}, access=access, function=lambda: output,
    )


def make_call(connection):
    call = Call("live_test", [])
    call.sideband = connection
    return call


async def test_session_started_sends_the_office_facts_and_the_date(monkeypatch):
    monkeypatch.setattr(office_facts, "tools", ToolSet([office_tool({"ok": True, "address": "214 Maple Street", "phone": "(503) 555-0142"})]))
    connection = FakeConnection()
    await office_facts.on_session_event(make_call(connection), STARTED)

    assert [message["delegation_id"] for message in connection.sent] == [None] * len(connection.sent)
    assert connection.sent[0]["event_id"] == "office_facts_1"
    # The date sentences and the facts together can be longer than one message.
    content = " ".join(message["content"] for message in connection.sent)
    assert content.startswith(office_facts.INTRO + " Today is Monday, 14 December 2026.")
    assert content.endswith('Result of get_office_info: {"address": "214 Maple Street", "phone": "(503) 555-0142"}')


async def test_other_events_send_nothing(monkeypatch):
    monkeypatch.setattr(office_facts, "tools", ToolSet([office_tool({"ok": True})]))
    connection = FakeConnection()
    await office_facts.on_session_event(make_call(connection), {"type": "session.delegation.created"})
    assert connection.sent == []


async def test_long_office_facts_are_sent_in_parts(monkeypatch):
    facts = {"ok": True, "notes": [f"Note number {number} about the office." for number in range(120)]}
    monkeypatch.setattr(office_facts, "tools", ToolSet([office_tool(facts)]))
    connection = FakeConnection()
    assert await office_facts.send_office_facts(make_call(connection)) is True
    assert len(connection.sent) > 1
    assert all(len(message["content"]) <= MAX_CONTENT_CHARACTERS for message in connection.sent)
    assert [message["event_id"] for message in connection.sent] == [f"office_facts_{n}" for n in range(1, len(connection.sent) + 1)]


@pytest.mark.parametrize("tool_list", [[], [office_tool({"ok": True}, access=WRITE)]])
async def test_no_read_tool_sends_nothing(monkeypatch, tool_list):
    monkeypatch.setattr(office_facts, "tools", ToolSet(tool_list))
    connection = FakeConnection()
    assert await office_facts.send_office_facts(make_call(connection)) is False
    assert connection.sent == []


async def test_a_tool_error_or_a_send_error_raises_nothing(monkeypatch):
    monkeypatch.setattr(office_facts, "tools", ToolSet([office_tool({"ok": False, "error": "no data"})]))
    assert await office_facts.send_office_facts(make_call(FakeConnection())) is False

    monkeypatch.setattr(office_facts, "tools", ToolSet([office_tool({"ok": True, "address": "x"})]))
    assert await office_facts.send_office_facts(make_call(FakeConnection(fail=True))) is False


async def test_the_dental_adapter_gives_every_office_fact(monkeypatch):
    monkeypatch.setattr(office_facts, "tools", load_tools("sectors.dental.adapter"))
    connection = FakeConnection()
    assert await office_facts.send_office_facts(make_call(connection)) is True
    text = " ".join(message["content"] for message in connection.sent)
    for fact in ("214 Maple Street, Suite 3", "Saturday", "Cleaning and exam", "145", "Delta Dental"):
        assert fact in text
