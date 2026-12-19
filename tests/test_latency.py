"""Tests for scripted_calls/latency.py: the kind of each turn and the latency numbers, from a small written log."""

import importlib.util
import json

from receptionist.settings import PROJECT_FOLDER

_spec = importlib.util.spec_from_file_location("scripted_latency", PROJECT_FOLDER / "scripted_calls" / "latency.py")
latency = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(latency)


def turn(number, answer_ms):
    return {"record": "turn_delay", "turn": number, "reply_delay_ms": 1000.0, "tool_delay_ms": None, "answer_ms": answer_ms}


def delegation(number, delegation_id, *records):
    return [{"delegation_id": delegation_id, **record} for record in records] + [
        {"record": "tool_delay", "turn": number, "delegation_id": delegation_id, "tool_delay_ms": 900.0}
    ]


READ = {"record": "delegation_tool", "tool": "find_patient"}


def write(action):
    return {"record": "delegation_write", "action": action, "tool": "book_appointment"}


def write_log(path, records):
    path.write_text("".join(json.dumps({"server_time_ms": 1797658847292.24, **record}) + "\n" for record in records), encoding="utf-8")
    return path


def test_each_turn_gets_the_kind_of_its_delegations(tmp_path):
    path = write_log(tmp_path / "call.jsonl", [
        turn(1, 1500.0),
        *delegation(2, "a", READ), turn(2, None), turn(2, 3000.0),
        *delegation(3, "b", write("stored")), turn(3, 3300.0),
        *delegation(4, "c", write("waiting")), turn(4, 3400.0),
        *delegation(5, "d", READ, write("ran")), turn(5, None),
        *delegation(6, "e"), turn(6, 2000.0),
    ])
    turns = latency.read_turns(path)
    assert [item["kind"] for item in turns] == ["alone", "read", "question", "repeated", "change", "no tool"]
    # The last record of turn 2 replaces the first record.
    assert [item["answer_ms"] for item in turns] == [1500.0, 3000.0, 3300.0, 3400.0, None, 2000.0]


def test_the_summary_has_the_count_the_median_and_the_slowest_time():
    turns = [{"turn": 1, "kind": "read", "answer_ms": value} for value in (3000.0, 2000.0, 9000.0, None)]
    [row] = latency.summary(turns)
    assert row == {"label": "Read tool", "turns": 3, "without_time": 1, "median_ms": 3000.0, "slowest_ms": 9000.0}
