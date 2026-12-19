"""Tests for receptionist/direct_results.py: the server sends a tool result to GPT-Live with no request that only writes a sentence.

The tests use the fakes of tests/test_delegation.py and the tools of all 3 sectors. No test sends a request over the network.
"""

import pytest

from receptionist.direct_results import change_details, direct_text
from receptionist.pending_writes import CONFIRMATION_REQUIRED, confirmation_request, waiting_result
from receptionist.backend import ToolCall, ToolResult
from receptionist.tool_text import MAX_CONTENT_CHARACTERS, result_text, spoken_value
from receptionist.tools import load_tools
from tests.test_delegation import (  # noqa: F401  (the fixtures run for each test of this file)
    BOOKING, FIRST_SLOT, IDENTITY, PATIENT, PATIENT_NAME, backend, block_network, call_log, caller, calls, delegation,
    delegation_created, dental_tools, feed, fresh_dental_data, log_folder, make_call, read_records, receptionist, say,
    settle, short_transcript_wait, slot_is_open, start, task_calls,
)

SECTORS = ("dental", "primary_care", "physical_therapy")
LOOKUP = (("find_patient", IDENTITY), ("list_open_slots", {}))
PREPARING_TOOLS = {"find_patient", "create_patient", "check_referral", "find_series_slots"}


async def delegate(call, backend, number, speech, *steps):
    backend.add(*steps)
    await feed(call, caller(speech), delegation_created(f"item_{number}"))
    await settle(call)
    return " ".join(message["content"] for message in call.sideband.results_for(f"item_{number}"))


async def new_call():
    call = make_call()
    await start(call)
    return call


# ---------------------------------------------------------------- lookups


async def test_a_lookup_in_a_workflow_with_a_write_tool_needs_no_request_for_the_sentence(backend):
    call = await new_call()
    text = await delegate(
        call, backend, 1, "Book a cleaning on Tuesday.", task_calls("book_appointment", ("find_patient", IDENTITY), ("list_open_slots", {"date": "2026-12-15"})),
    )
    assert len(backend.requests) == 1
    assert PATIENT_NAME in text and "Tuesday, December 15, 2026" in text and "8:30 AM" in text
    assert "slot-" not in text and "patient-" not in text
    # GPT-Live can speak every word of the result, so the result has no contact details of the patient.
    assert PATIENT["phone"] not in text and "1985" not in text
    [direct] = [r for r in read_records(call_log.log_path(call)) if r["record"] == "delegation_direct_result"]
    assert direct["tools"] == ["find_patient", "list_open_slots"]


async def test_a_tool_that_prepares_another_tool_gets_a_follow_up_request(backend):
    call = await new_call()
    text = await delegate(
        call, backend, 1, "Cancel my appointment.", task_calls("reschedule_or_cancel", ("find_patient", IDENTITY)), say("Cancel it?"),
    )
    assert text == "Cancel it?" and backend.requests[-1]["kind"] == "results"


@pytest.mark.parametrize("sector", SECTORS)
def test_the_tools_that_prepare_another_tool_are_marked_in_every_sector(sector):
    tools = load_tools(f"sectors.{sector}.adapter")
    assert {tool.name for tool in tools if tool.needs_next_step} == PREPARING_TOOLS & set(tools.names())


async def test_a_repeated_lookup_gets_a_follow_up_request(backend):
    """The caller picks a time. The backend model repeats the lookup first. The result has nothing new, so the model goes on."""
    call = await new_call()
    await delegate(call, backend, 1, "Book a cleaning.", task_calls("book_appointment", *LOOKUP))
    text = await delegate(call, backend, 2, "The first time works.", calls(*LOOKUP), calls(("book_appointment", BOOKING)))
    assert delegation.pending_write(call).arguments == BOOKING
    assert "ask the caller to say yes" in text


async def test_an_error_result_gets_a_follow_up_request(backend):
    call = await new_call()
    wrong = {**IDENTITY, "date_of_birth": "1985-04-13"}
    text = await delegate(
        call, backend, 1, "Book a cleaning.", task_calls("book_appointment", ("find_patient", wrong), ("list_open_slots", {})), say("Please spell the name."),
    )
    assert text == "Please spell the name."


@pytest.mark.parametrize("sector", SECTORS)
def test_the_open_times_of_every_sector_fit_in_one_message(sector):
    slots = load_tools(f"sectors.{sector}.adapter").get("list_open_slots").function()
    text = result_text("list_open_slots", slots)
    assert len(slots["slots"]) >= 5
    assert len(text) < MAX_CONTENT_CHARACTERS
    assert "slot-" not in text and "T09" not in text


# ---------------------------------------------------------------- changes


async def test_the_server_writes_the_confirmation_question_and_the_result_of_the_change(backend):
    call = await new_call()
    await delegate(call, backend, 1, "Book.", task_calls("book_appointment", ("find_patient", IDENTITY), ("list_open_slots", {})))
    count = len(backend.requests)
    question = await delegate(call, backend, 2, "The first time.", calls(("book_appointment", BOOKING)))
    assert len(backend.requests) == count + 1
    assert slot_is_open(FIRST_SLOT)
    for word in ("ask the caller to say yes", "has not made the change", PATIENT_NAME, "Monday, December 14, 2026", "Cleaning"):
        assert word in question
    assert "slot-" not in question and "patient-" not in question

    await feed(call, receptionist("Maria Gonzalez, Monday at eight, for a cleaning. Is that right?"))
    # The reply is longer than a plain yes, so the backend model handles the reply.
    done = await delegate(call, backend, 3, "Yes, that day is good for my husband too.", calls(("book_appointment", BOOKING)))
    assert len(backend.requests) == count + 2
    assert not slot_is_open(FIRST_SLOT)
    assert "The change is made" in done and "Monday, December 14, 2026" in done


async def test_a_change_with_an_id_that_no_result_explains_gets_a_follow_up_request(backend):
    """The server cannot name the day of a slot that no tool result of the call lists."""
    call = await new_call()
    text = await delegate(
        call, backend, 1, "Book.", task_calls("book_appointment", ("find_patient", IDENTITY)),
        calls(("book_appointment", BOOKING)), say("Shall I book the visit?"),
    )
    assert text == "Shall I book the visit?"


def history_of(*pairs):
    return [{"tool": name, "arguments": arguments, "result": result} for name, arguments, result in pairs]


SECTOR_PATIENTS = {
    "dental": ("Maria Gonzalez", "1985-04-12"),
    "primary_care": ("Samuel Whitaker", "1958-07-23"),
    "physical_therapy": ("Linda Park", "1962-09-30"),
}


@pytest.mark.parametrize("sector", SECTORS)
def test_the_question_names_the_details_of_each_change_in_every_sector(sector):
    """Every write tool of every sector gets a question with each detail in words and with no ID."""
    tools = load_tools(f"sectors.{sector}.adapter")
    name, birth = SECTOR_PATIENTS[sector]
    found = tools.get("find_patient").function(name, birth)
    slots = tools.get("list_open_slots").function()
    history = history_of(("find_patient", {}, found), ("list_open_slots", {}, slots))
    patient = found["patients"][0]
    appointment, slot = patient["appointments"][0], slots["slots"][0]
    values = {
        "patient_id": patient["patient_id"], "appointment_id": appointment["appointment_id"], "slot_id": slot["slot_id"],
        "new_slot_id": slot["slot_id"], "slot_ids": [item["slot_id"] for item in slots["slots"][:2]], "reason": "knee pain",
        "first_name": "Ana", "last_name": "Testcaller", "date_of_birth": "1990-05-17", "phone": "555-0199",
        "summary": "Wants a call.", "caller_name": "Ana", "callback_number": "555-0199", "medication": "lisinopril", "pharmacy": "Main Street",
    }
    for tool_name in tools.write_names():
        tool = tools.get(tool_name)
        arguments = {field: values[field] for field in tool.parameters["properties"]}
        text = change_details(tool_name, arguments, history)
        assert text is not None, tool_name
        assert not any(part in text for part in ("slot-", "patient-", "appointment-", "_id")), text
        if "patient_id" in arguments:
            assert name in text
        if "reason" in arguments:
            assert "knee pain" in text


def test_the_question_of_a_move_names_the_current_time_and_the_new_time():
    tools = load_tools("sectors.dental.adapter")
    found = tools.get("find_patient").function(PATIENT_NAME, PATIENT["date_of_birth"])
    slots = tools.get("list_open_slots").function()
    history = history_of(("find_patient", {}, found), ("list_open_slots", {}, slots))
    appointment = found["patients"][0]["appointments"][0]
    text = change_details("reschedule_appointment", {"appointment_id": appointment["appointment_id"], "new_slot_id": slots["slots"][-1]["slot_id"]}, history)
    assert "New slot" in text and "Appointment" in text
    assert spoken_value(appointment["start"]) in text and spoken_value(slots["slots"][-1]["start"]) in text


def test_an_unclear_reply_gets_the_reply_and_the_details_without_a_backend_request():
    arguments = {"summary": "Wants a call.", "caller_name": "Ana"}
    call = ToolCall(call_id="c1", name="save_staff_summary", arguments=arguments)
    output = waiting_result("save_staff_summary", arguments, "When do they call?")
    text = direct_text(load_tools("sectors.dental.adapter"), [call], [ToolResult(call_id="c1", output=output)], [])
    assert "When do they call?" in text and "has not made the change" in text and "Ana" in text


def test_a_second_change_in_one_response_gets_a_follow_up_request():
    arguments = {"summary": "Wants a call."}
    tool_calls = [ToolCall(call_id=f"c{n}", name="save_staff_summary", arguments=arguments) for n in (1, 2)]
    results = [
        ToolResult(call_id="c1", output=confirmation_request("save_staff_summary", arguments)),
        ToolResult(call_id="c2", output={"ok": False, "error_code": "one_write_at_a_time", "error": "One change at a time."}),
    ]
    assert results[0].output["error_code"] == CONFIRMATION_REQUIRED
    assert direct_text(load_tools("sectors.dental.adapter"), tool_calls, results, []) is None
