"""Tests for receptionist/verified_ids.py and for the identity check of the delegation runner.

The identity check refuses each patient ID and each appointment ID that was not verified in the current call.
The tests use the fakes of tests/test_delegation.py. No test sends a request over the network.
"""

from pathlib import Path

import pytest

from receptionist.pending_writes import CONFIRMATION_REQUIRED
from receptionist.tools import READ, WRITE, Tool, ToolSet
from receptionist.verified_ids import ID_NOT_VERIFIED, VerifiedIds
from receptionist.workflows import Workflow, WorkflowSet
from sectors.dental import tools as dental_tools
from tests.test_delegation import (  # noqa: F401  (the fixtures run for each test of this file)
    BOOKING, FIRST_SLOT, IDENTITY, NEW_PATIENT, NEW_PATIENT_READING, PATIENT, READING, SECOND_SLOT,
    backend, block_network, call_log, caller, calls, delegation, delegation_created, feed, fresh_dental_data,
    load_data, log_folder, make_call, outputs_of, read_records, receptionist, say, settle, short_transcript_wait, slot_is_open, start, task_calls,
)

APPOINTMENT = next(item for item in load_data("appointments.json") if item["patient_id"] == PATIENT["patient_id"])
OTHER_APPOINTMENT = next(item for item in load_data("appointments.json") if item["patient_id"] != PATIENT["patient_id"])


def tool(verifies=False, access=READ):
    return Tool("a_tool", "A tool for the tests.", {"type": "object"}, access, lambda: None, verifies_identity=verifies)


# ---------------------------------------------------------------- the record of the verified IDs


def test_a_tool_does_not_verify_the_identity_by_default():
    assert Tool("a_tool", "A tool for the tests.", {"type": "object"}, READ, lambda: None).verifies_identity is False


def test_the_ids_of_a_verifying_tool_are_verified():
    ids = VerifiedIds()
    ids.add_from_result(tool(verifies=True), {"ok": True, "patients": [{"patient_id": "p1", "appointments": [{"appointment_id": "a1"}]}]})
    assert ids.unverified({"patient_id": "p1", "appointment_id": "a1"}) == []
    assert ids.unverified({"patient_id": "p2"}) == ["patient_id"]
    # A patient ID does not verify an appointment ID with the same text.
    assert ids.unverified({"appointment_id": "p1"}) == ["appointment_id"]


@pytest.mark.parametrize("output", [
    {"ok": False, "patient_id": "p1"}, {"patient_id": "p1"}, "patient_id p1", None, [{"patient_id": "p1"}],
])
def test_a_result_without_ok_true_verifies_nothing(output):
    ids = VerifiedIds()
    ids.add_from_result(tool(verifies=True), output)
    assert ids.unverified({"patient_id": "p1"}) == ["patient_id"]


def test_another_tool_verifies_only_an_appointment_of_a_verified_patient():
    ids = VerifiedIds()
    ids.add_from_result(tool(verifies=True), {"ok": True, "patient": {"patient_id": "p1"}})
    ids.add_from_result(tool(access=WRITE), {"ok": True, "appointments": [
        {"appointment_id": "a1", "patient_id": "p1"}, {"appointment_id": "a2", "patient_id": "p2"}, {"appointment_id": "a3"},
    ]})
    assert ids.unverified({"appointment_id": "a1"}) == []
    assert ids.unverified({"appointment_id": "a2"}) == ["appointment_id"]
    assert ids.unverified({"appointment_id": "a3"}) == ["appointment_id"]
    assert ids.unverified({"patient_id": "p2"}) == ["patient_id"]


def test_an_id_inside_a_list_or_with_a_wrong_type_is_checked():
    ids = VerifiedIds()
    assert ids.unverified({"visits": [{"patient_id": "p1"}]}) == ["patient_id"]
    assert ids.unverified({"patient_id": ["p1"]}) == ["patient_id"]
    assert ids.unverified({"patient_id": ""}) == ["patient_id"]
    assert ids.unverified({"patient_id": None, "slot_id": "slot-1"}) == []


# ---------------------------------------------------------------- the check in the delegation runner


async def delegate(call, backend, number, speech, *steps):
    backend.add(*steps)
    await feed(call, caller(speech), delegation_created(f"item_{number}"))
    await settle(call)


async def new_call(session_id="live_test_1"):
    call = make_call(session_id)
    await start(call)
    return call


def appointment_ids():
    with dental_tools.STORE.lock:
        return [item["appointment_id"] for item in dental_tools.STORE.store()["appointments"]]


@pytest.mark.parametrize("workflow, tool_name, arguments", [
    ("reschedule_or_cancel", "cancel_appointment", {"appointment_id": APPOINTMENT["appointment_id"]}),
    ("reschedule_or_cancel", "reschedule_appointment", {"appointment_id": APPOINTMENT["appointment_id"], "new_slot_id": FIRST_SLOT}),
    ("book_appointment", "book_appointment", BOOKING),
    ("pass_to_staff", "save_staff_summary", {"summary": "Call back.", "patient_id": PATIENT["patient_id"]}),
])
async def test_a_write_with_an_unverified_id_is_refused_and_not_stored(backend, workflow, tool_name, arguments):
    call = await new_call()
    await delegate(call, backend, 1, "Change the appointment.", task_calls(workflow, (tool_name, arguments)), say("What is your date of birth?"))

    [result] = backend.results_of(tool_name)
    assert result["ok"] is False and result["error_code"] == ID_NOT_VERIFIED
    assert delegation.pending_write(call) is None
    assert APPOINTMENT["appointment_id"] in appointment_ids() and slot_is_open(FIRST_SLOT)
    [record] = [r for r in read_records(call_log.log_path(call)) if r["record"] == "delegation_unverified_id"]
    assert record["tool"] == tool_name


async def test_the_refusal_is_the_same_for_a_known_id_and_an_unknown_id(backend):
    call = await new_call()
    await delegate(
        call, backend, 1, "Cancel the appointment.", task_calls("reschedule_or_cancel", ("cancel_appointment", {"appointment_id": APPOINTMENT["appointment_id"]})),
        calls(("cancel_appointment", {"appointment_id": "appointment-999"})), say("What is your date of birth?"),
    )
    known, unknown = backend.results_of("cancel_appointment")
    assert known == unknown


async def test_the_name_with_a_wrong_date_of_birth_verifies_nothing(backend):
    call = await new_call()
    await delegate(
        call, backend, 1, "Cancel the appointment of Maria Gonzalez.", task_calls("reschedule_or_cancel", ("find_patient", {**IDENTITY, "date_of_birth": "1985-04-13"})),
        calls(("cancel_appointment", {"appointment_id": APPOINTMENT["appointment_id"]})), say("I found no record."),
    )
    assert backend.results_of("find_patient")[0]["error_code"] == "unknown_patient"
    assert backend.results_of("cancel_appointment")[0]["error_code"] == ID_NOT_VERIFIED


async def test_a_verified_caller_cancels_the_own_appointment_and_no_other_appointment(backend):
    call = await new_call()
    own = ("cancel_appointment", {"appointment_id": APPOINTMENT["appointment_id"]})
    other = ("cancel_appointment", {"appointment_id": OTHER_APPOINTMENT["appointment_id"]})
    await delegate(
        call, backend, 1, "Cancel my appointment.", task_calls("reschedule_or_cancel", ("find_patient", IDENTITY)),
        calls(other), calls(own),
    )
    assert [result["error_code"] for result in outputs_of(call, "cancel_appointment")] == [ID_NOT_VERIFIED, CONFIRMATION_REQUIRED]
    await feed(call, receptionist(READING))
    await delegate(call, backend, 2, "Yes, please.", calls(own))
    assert outputs_of(call, "cancel_appointment")[-1]["ok"] is True
    assert APPOINTMENT["appointment_id"] not in appointment_ids() and OTHER_APPOINTMENT["appointment_id"] in appointment_ids()


async def test_an_id_verified_in_one_call_is_refused_in_another_call(backend):
    first = await new_call("live_test_1")
    await delegate(first, backend, 1, "Cancel my appointment.", task_calls("reschedule_or_cancel", ("find_patient", IDENTITY)), say("Cancel it?"))
    second = await new_call("live_test_2")
    await delegate(
        second, backend, 2, "Cancel the appointment.", task_calls("reschedule_or_cancel", ("cancel_appointment", {"appointment_id": APPOINTMENT["appointment_id"]})), say("What is your name?"),
    )
    assert backend.results_of("cancel_appointment")[0]["error_code"] == ID_NOT_VERIFIED


async def test_an_id_in_the_same_response_as_find_patient_is_refused(backend):
    """The backend model cannot know the ID before the result of find_patient, so the ID is a guess."""
    call = await new_call()
    await delegate(
        call, backend, 1, "Book a cleaning.", task_calls("book_appointment", ("find_patient", IDENTITY), ("book_appointment", BOOKING)), say("Which day?"),
    )
    assert backend.results_of("book_appointment")[0]["error_code"] == ID_NOT_VERIFIED


async def test_a_new_patient_books_and_then_cancels_in_the_same_call(backend):
    call = await new_call()
    create = ("create_patient", NEW_PATIENT)
    await delegate(call, backend, 1, "I'm a new patient.", task_calls("book_appointment", create))
    await feed(call, receptionist(NEW_PATIENT_READING))
    await delegate(call, backend, 2, "Yes.", calls(create), say("Which time?"))
    patient_id = outputs_of(call, "create_patient")[-1]["patient"]["patient_id"]

    book = ("book_appointment", {"patient_id": patient_id, "slot_id": SECOND_SLOT})
    await feed(call, receptionist("Which time?"))
    await delegate(call, backend, 3, "The second time.", calls(book), say(READING))
    await feed(call, receptionist(READING))
    await delegate(call, backend, 4, "Yes.", calls(book))
    booked = outputs_of(call, "book_appointment")[-1]
    assert booked["ok"] is True

    # The server verified the new appointment ID when the server booked the appointment for the verified patient.
    cancel = ("cancel_appointment", {"appointment_id": booked["appointment"]["appointment_id"]})
    await feed(call, receptionist("You're booked."))
    await delegate(call, backend, 5, "Cancel the visit.", task_calls("reschedule_or_cancel", cancel), say(READING))
    assert outputs_of(call, "cancel_appointment")[-1]["error_code"] == CONFIRMATION_REQUIRED


# ---------------------------------------------------------------- the patient ID that the server fills in


@pytest.fixture
def patient_tool(monkeypatch):
    """Add a lookup tool that needs only the patient ID to the booking workflow, as check_referral of physical therapy."""
    seen = []

    def check(patient_id):
        seen.append(patient_id)
        return {"ok": True, "valid": True}

    check_tool = Tool("check_patient", "Check the patient.", {
        "type": "object", "properties": {"patient_id": {"type": "string"}}, "required": ["patient_id"],
    }, READ, check, needs_next_step=True)
    tools = ToolSet([*delegation._all_tools(), check_tool])
    workflow = Workflow("book_appointment", "Book.", tuple(tools.names()), Path("book.toml"))
    monkeypatch.setattr(delegation, "workflow_set", WorkflowSet([workflow], tools))
    return seen


async def test_the_server_fills_in_the_patient_id_from_the_lookup_of_the_same_response(backend, patient_tool):
    call = await new_call()
    # check_patient comes first in the response. The server still runs find_patient first.
    await delegate(call, backend, 1, "Book.", task_calls("book_appointment", ("check_patient", {}), ("find_patient", IDENTITY), ("list_open_slots", {})))
    assert patient_tool == [PATIENT["patient_id"]]
    assert len(backend.requests) == 1
    assert [entry["tool"] for entry in delegation._state(call).tool_history] == ["check_patient", "find_patient", "list_open_slots"]
    assert delegation._state(call).tool_history[0]["arguments"] == {"patient_id": PATIENT["patient_id"]}


@pytest.mark.parametrize("pairs", [
    (("check_patient", {}), ("find_patient", {**IDENTITY, "date_of_birth": "1985-04-13"})),
    (("check_patient", {}),),
    (("check_patient", {}), ("find_patient", IDENTITY), ("find_patient", {"name": "Daniel Okafor", "date_of_birth": "1979-09-30"})),
])
async def test_the_server_fills_in_no_patient_id_without_exactly_one_patient(backend, patient_tool, pairs):
    call = await new_call()
    await delegate(call, backend, 1, "Book.", task_calls("book_appointment", *pairs), say("What is your date of birth?"))
    assert patient_tool == []
    assert outputs_of(call, "check_patient")[0]["error_code"] == ID_NOT_VERIFIED
