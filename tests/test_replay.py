"""Replay tests: replay each saved call with the server code and compare the tool calls and the tool delays.

The tests read the saved calls in the folder of the environment variable REPLAY_FOLDER, or in
saved_calls/ when the variable is not set. The environment variable REPLAY_SPEED divides each saved
wait between two inputs (default 40). replay/runner.py describes the steps of one replay.

The tests open no network connection. replay/fakes.py replaces the backend model client and the
sideband connection, and refuses every connection to another computer.
"""

import asyncio
import json
import os
import socket
from pathlib import Path

import pytest

from receptionist.settings import PROJECT_FOLDER
from replay import fakes, read_saved_call, replay_call
from replay.saved_call import RecordedDelegation, RecordedResponse, RecordedToolCall, without_selection

REPLAY_FOLDER = Path(os.environ.get("REPLAY_FOLDER") or PROJECT_FOLDER / "saved_calls")
REPLAY_SPEED = float(os.environ.get("REPLAY_SPEED") or 40)
SAVED_CALLS = sorted(REPLAY_FOLDER.glob("*.jsonl")) if REPLAY_FOLDER.is_dir() else []


# ---------------------------------------------------------------- the saved calls

# The tool runs of a saved call that the server code no longer makes: the delegation ID and the tools of the saved call.
# A replay of these delegations must run no tool.
TOOLS_NOT_RUN_NOW = {
    # The caller said "Great. Thank you. Bye", which is not a clear agreement.
    "item_EvOGYHPuLlrCrKjNhlzR8": ["book_appointment"],
    "item_EvPC9sPMzwb9PsEI1kkCh": ["book_appointment"],
    # The caller asked "When did I say it's a cleaning and an exam", which is not a clear agreement.
    "item_EvPlm7Ka4QG6HbeTvXjlE": ["book_appointment"],
    # The caller gave a name and no date of birth, so find_patient returned an error and verified no patient ID.
    # The server refuses the saved patient ID (receptionist/verified_ids.py).
    "item_Ev7tUXBzImb19muQraYop": ["book_appointment"],
    "item_EvOyywpvsLBczAfCQLKvz": ["book_appointment"],
}


# After a change, the server now looks up the patient again and tells GPT-Live the real appointments. The saved call has no such lookup.
PATIENT_LOOKUP_AFTER_A_CHANGE = {"item_EwixtRnfDTwEzTmIqS0Kf": ["cancel_appointment"]}


def expected_problems(report) -> list[str]:
    return [
        f"Delegation {item.delegation_id}: the saved call ran the tools {PATIENT_LOOKUP_AFTER_A_CHANGE[item.delegation_id]}. "
        f"The replay ran the tools {PATIENT_LOOKUP_AFTER_A_CHANGE[item.delegation_id] + ['find_patient']}."
        for item in report.delegations
        if item.delegation_id in PATIENT_LOOKUP_AFTER_A_CHANGE
    ] + [
        f"Delegation {item.delegation_id}: the saved call ran the tools {TOOLS_NOT_RUN_NOW[item.delegation_id]}. The replay ran the tools []."
        for item in report.delegations
        if item.delegation_id in TOOLS_NOT_RUN_NOW
    ]


@pytest.mark.skipif(not SAVED_CALLS, reason=f"{REPLAY_FOLDER} has no saved call")
@pytest.mark.parametrize("path", SAVED_CALLS, ids=[path.name for path in SAVED_CALLS])
async def test_saved_call_replays_with_the_same_tool_calls(path, tmp_path):
    files_before = sorted(REPLAY_FOLDER.iterdir())

    report = await replay_call(path, speed=REPLAY_SPEED, log_folder=tmp_path / "replay_logs")

    assert report.problems == expected_problems(report), report.summary()
    for item in report.delegations:
        for run in item.replay_tools:
            assert run.duration_ms is not None, report.summary()
    # The replay writes the replay log into tmp_path, never into the folder of saved calls.
    assert sorted(REPLAY_FOLDER.iterdir()) == files_before


# ---------------------------------------------------------------- small written logs


def _write_log(path: Path, saved_tool: str, tool_arguments: list | None = None) -> Path:
    """Write a call log with one delegation. The backend response calls get_office_info. The saved tool run is saved_tool.

    tool_arguments, when given, is the "tool_arguments" field of the delegation_backend record.
    """
    start = 1797279561000.0
    delegation_id = "item_replay_test_1"
    records = [
        {"server_time_ms": start, "record": "call_start", "session_id": "live_replay_test", "created_at_ms": start},
        {"server_time_ms": start + 100, "record": "session_event", "event": {"type": "session.started"}},
        {"server_time_ms": start + 200, "record": "audio_measurement",
         "measurement": {"type": "audio.speech", "time_ms": start + 150, "source": "caller", "edge": "start"}},
        {"server_time_ms": start + 900, "record": "session_event", "event": {
            "type": "session.input_transcript.delta", "delta": "What are your hours?", "start_ms": 100, "end_ms": 900}},
        {"server_time_ms": start + 1000, "record": "audio_measurement",
         "measurement": {"type": "audio.speech", "time_ms": start + 950, "source": "caller", "edge": "end"}},
        {"server_time_ms": start + 1100, "record": "session_event", "event": {
            "type": "session.delegation.created", "delegation": {"id": delegation_id, "target": "client", "type": "delegation"}}},
        {"server_time_ms": start + 1101, "record": "delegation_start", "delegation_id": delegation_id, "workflow": None},
        {"server_time_ms": start + 2500, "record": "delegation_backend", "delegation_id": delegation_id, "step": "first",
         "provider": "openai", "model": "gpt-6-luna", "duration_ms": 1399.0, "tool_calls": ["get_office_info", "choose_workflow"]},
        {"server_time_ms": start + 2501, "record": "delegation_workflow", "delegation_id": delegation_id,
         "workflow": "office_questions", "previous": None},
        {"server_time_ms": start + 2502, "record": "delegation_tool", "delegation_id": delegation_id, "tool": saved_tool,
         "access": "read", "duration_ms": 0.5, "is_error": False},
        {"server_time_ms": start + 2503, "record": "tool_delay", "turn": 1, "delegation_id": delegation_id,
         "tool_delay_ms": 1403.0, "after_turn_sent": False},
        {"server_time_ms": start + 4000, "record": "session_event", "event": {"type": "session.closed", "reason": "close_requested"}},
        {"server_time_ms": start + 4001, "record": "call_end"},
    ]
    if tool_arguments is not None:
        records[7]["tool_arguments"] = tool_arguments
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    return path


def test_reader_finds_the_workflow_argument_of_choose_workflow(tmp_path):
    saved = read_saved_call(_write_log(tmp_path / "call.jsonl", "get_office_info"))

    delegation = saved.delegations["item_replay_test_1"]
    calls = {call.name: call.arguments for call in delegation.responses[0].tool_calls}
    assert calls == {"get_office_info": None, "choose_workflow": {"workflow": "office_questions"}}
    assert [run.name for run in delegation.tool_runs] == ["get_office_info"]
    assert delegation.tool_delay_ms == 1403.0
    assert [item.record for item in saved.inputs].count("session_event") == 4


async def test_matching_log_has_no_problem_and_a_tool_delay(tmp_path):
    path = _write_log(tmp_path / "call.jsonl", "get_office_info")

    report = await replay_call(path, speed=REPLAY_SPEED, log_folder=tmp_path / "replay_logs")

    assert report.problems == [], report.summary()
    [item] = report.delegations
    assert [run.name for run in item.replay_tools] == ["get_office_info"]
    assert item.replay_tool_delay_ms is not None
    # The replay backend model answers at once, so the replay tool delay has no model time.
    assert item.replay_tool_delay_ms < item.saved_tool_delay_ms
    assert item.missing_arguments == ["get_office_info"]


async def test_different_tool_call_is_a_problem(tmp_path):
    path = _write_log(tmp_path / "call.jsonl", "list_open_slots")

    report = await replay_call(path, speed=REPLAY_SPEED, log_folder=tmp_path / "replay_logs")

    assert len(report.problems) == 1, report.summary()
    assert "list_open_slots" in report.problems[0]
    assert "get_office_info" in report.problems[0]


async def test_saved_arguments_reach_the_tool_and_the_new_log(tmp_path):
    arguments = [{"topic": "hours"}, {"workflow": "office_questions"}]
    path = _write_log(tmp_path / "call.jsonl", "get_office_info", tool_arguments=arguments)
    replay_logs = tmp_path / "replay_logs"

    report = await replay_call(path, speed=REPLAY_SPEED, log_folder=replay_logs)

    assert report.problems == [], report.summary()
    [item] = report.delegations
    assert item.missing_arguments == []
    # The delegation runner wrote the arguments of each tool call into the replay log.
    [log_file] = replay_logs.glob("*.jsonl")
    records = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    backend_records = [record for record in records if record["record"] == "delegation_backend"]
    assert backend_records, "the replay log has no delegation_backend record"
    for record in backend_records:
        assert len(record["tool_arguments"]) == len(record["tool_calls"])
    first = backend_records[0]
    # The replay leaves out the saved call of choose_workflow, because the server has no such tool now.
    assert dict(zip(first["tool_calls"], first["tool_arguments"])) == {"get_office_info": {"topic": "hours"}}


def test_a_saved_response_that_only_chose_a_task_is_left_out():
    def response(*names):
        return RecordedResponse(step="first", tool_calls=[RecordedToolCall(name=name, arguments={}) for name in names])

    saved = RecordedDelegation(delegation_id="item_1", responses=[response("choose_workflow"), response("choose_workflow", "find_patient"), response()])
    kept = without_selection({"item_1": saved})["item_1"].responses
    assert [[tool_call.name for tool_call in item.tool_calls] for item in kept] == [["find_patient"], []]


def test_network_block_refuses_another_computer():
    with fakes.block_network():
        with pytest.raises(OSError):
            socket.create_connection(("api.openai.com", 443), timeout=1)


async def test_a_saved_response_waits_until_the_replay_sent_the_earlier_inputs():
    """The saved call got the response at server time 2000 ms. The replay returns the response only after the input at 1500 ms."""
    delegation = RecordedDelegation(
        delegation_id="item_wait_1",
        responses=[RecordedResponse(step="book_appointment", tool_calls=[], server_time_ms=2000.0)],
    )
    script = fakes.BackendScript(delegations={"item_wait_1": delegation})
    script.delegation_started("item_wait_1")
    script.set_next_input(1500.0)

    task = asyncio.create_task(script.next_response("prompt", None), name="delegation item_wait_1")
    await asyncio.sleep(0.02)
    assert not task.done()
    assert script.busy_tasks() == []

    script.set_next_input(2500.0)
    result = await asyncio.wait_for(task, timeout=1)
    assert result.tool_calls == ()
    assert script.used == {"item_wait_1": 1}
