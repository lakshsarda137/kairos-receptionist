"""Tests for placeholder/tools.py.

Each test reads the expected values from the JSON files in placeholder/data/.
No test writes an office fact into the test code.
No test sends a request over the network.
"""

import hashlib
import json
from pathlib import Path

import pytest

from placeholder import tools

DATA_FOLDER = Path(__file__).resolve().parents[1] / "data"


def load_data(file_name):
    return json.loads((DATA_FOLDER / file_name).read_text(encoding="utf-8"))


def data_file_hashes():
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(DATA_FOLDER.glob("*.json"))}


def full_name(patient):
    return f"{patient['first_name']} {patient['last_name']}"


def open_slot_ids():
    taken = {appointment["slot_id"] for appointment in load_data("appointments.json")}
    return [slot["slot_id"] for slot in load_data("slots.json") if slot["slot_id"] not in taken]


def assert_json_encodable(result):
    assert json.loads(json.dumps(result)) == result


def assert_error(result, error_code):
    assert result["ok"] is False
    assert result["error_code"] == error_code
    assert isinstance(result["error"], str) and result["error"]
    assert_json_encodable(result)


@pytest.fixture(autouse=True)
def fresh_store():
    """Reload the sample data into memory before each test and after each test."""
    tools.reset()
    yield
    tools.reset()


# The tools read the sample data from placeholder/data/.


def test_data_folder_is_the_placeholder_data_folder():
    assert Path(tools.DATA_FOLDER).resolve() == DATA_FOLDER


# Find a patient by name.


def test_find_patient_by_full_name_returns_the_patient_from_the_sample_data():
    patient = load_data("patients.json")[0]
    result = tools.find_patient(name=full_name(patient))
    assert result["ok"] is True
    assert [match["patient_id"] for match in result["patients"]] == [patient["patient_id"]]
    match = result["patients"][0]
    assert match["name"] == full_name(patient)
    assert match["date_of_birth"] == patient["date_of_birth"]
    assert match["phone"] == patient["phone"]
    assert_json_encodable(result)


def test_find_patient_ignores_letter_case_and_extra_spaces():
    patient = load_data("patients.json")[0]
    result = tools.find_patient(name=f"  {full_name(patient).upper()}  ")
    assert [match["patient_id"] for match in result["patients"]] == [patient["patient_id"]]


def test_find_patient_by_last_name_returns_every_patient_with_that_last_name():
    patients = load_data("patients.json")
    last_name = patients[1]["last_name"]
    expected = [patient["patient_id"] for patient in patients if patient["last_name"] == last_name]
    assert len(expected) >= 2
    result = tools.find_patient(name=last_name)
    assert [match["patient_id"] for match in result["patients"]] == expected


def test_find_patient_lists_the_appointments_of_the_patient():
    appointment = load_data("appointments.json")[0]
    patient = next(p for p in load_data("patients.json") if p["patient_id"] == appointment["patient_id"])
    slot = next(s for s in load_data("slots.json") if s["slot_id"] == appointment["slot_id"])
    result = tools.find_patient(name=full_name(patient))
    listed = result["patients"][0]["appointments"]
    assert listed == [
        {
            "appointment_id": appointment["appointment_id"],
            "slot_id": slot["slot_id"],
            "start": slot["start"],
            "end": slot["end"],
            "provider": slot["provider"],
            "reason": appointment["reason"],
        }
    ]


def test_find_patient_with_unknown_name_returns_an_error_result():
    result = tools.find_patient(name="Nobody Unknownperson")
    assert_error(result, "unknown_patient")
    assert "Nobody Unknownperson" in result["error"]


def test_find_patient_with_empty_name_returns_an_error_result():
    assert_error(tools.find_patient(name="   "), "invalid_argument")


# List open appointment slots.


def test_list_open_slots_returns_every_slot_without_an_appointment():
    result = tools.list_open_slots()
    assert result["ok"] is True
    assert [slot["slot_id"] for slot in result["slots"]] == open_slot_ids()
    slots_by_id = {slot["slot_id"]: slot for slot in load_data("slots.json")}
    for slot in result["slots"]:
        assert slot == slots_by_id[slot["slot_id"]]
    assert_json_encodable(result)


def test_list_open_slots_for_one_date_returns_only_the_open_slots_on_that_date():
    first_open = next(s for s in load_data("slots.json") if s["slot_id"] in open_slot_ids())
    date = first_open["start"][:10]
    expected = [
        slot["slot_id"]
        for slot in load_data("slots.json")
        if slot["slot_id"] in open_slot_ids() and slot["start"].startswith(date)
    ]
    result = tools.list_open_slots(date=date)
    assert [slot["slot_id"] for slot in result["slots"]] == expected
    assert result["date"] == date


def test_list_open_slots_with_wrong_date_format_returns_an_error_result():
    assert_error(tools.list_open_slots(date="next Tuesday"), "invalid_date")


# Book an appointment.


def test_book_appointment_in_an_open_slot_creates_the_appointment_in_memory():
    patient = load_data("patients.json")[3]
    slot_id = open_slot_ids()[0]
    result = tools.book_appointment(patient_id=patient["patient_id"], slot_id=slot_id, reason="Checkup")
    assert result["ok"] is True
    appointment = result["appointment"]
    assert appointment["patient_id"] == patient["patient_id"]
    assert appointment["patient_name"] == full_name(patient)
    assert appointment["slot_id"] == slot_id
    assert appointment["reason"] == "Checkup"
    assert_json_encodable(result)
    assert slot_id not in [slot["slot_id"] for slot in tools.list_open_slots()["slots"]]
    found = tools.find_patient(name=full_name(patient))["patients"][0]["appointments"]
    assert [item["appointment_id"] for item in found] == [appointment["appointment_id"]]


def test_book_appointment_gives_each_new_appointment_a_new_id():
    patient_id = load_data("patients.json")[3]["patient_id"]
    first_slot, second_slot = open_slot_ids()[:2]
    first = tools.book_appointment(patient_id=patient_id, slot_id=first_slot)
    second = tools.book_appointment(patient_id=patient_id, slot_id=second_slot)
    existing_ids = {appointment["appointment_id"] for appointment in load_data("appointments.json")}
    new_ids = {first["appointment"]["appointment_id"], second["appointment"]["appointment_id"]}
    assert len(new_ids) == 2
    assert not new_ids & existing_ids


def test_book_appointment_for_unknown_patient_returns_an_error_result():
    result = tools.book_appointment(patient_id="patient-unknown", slot_id=open_slot_ids()[0])
    assert_error(result, "unknown_patient")
    assert [slot["slot_id"] for slot in tools.list_open_slots()["slots"]] == open_slot_ids()


def test_book_appointment_in_a_taken_slot_returns_an_error_result():
    patient_id = load_data("patients.json")[3]["patient_id"]
    taken_slot_id = load_data("appointments.json")[0]["slot_id"]
    assert_error(tools.book_appointment(patient_id=patient_id, slot_id=taken_slot_id), "slot_not_open")


def test_book_appointment_in_an_unknown_slot_returns_an_error_result():
    patient_id = load_data("patients.json")[3]["patient_id"]
    assert_error(tools.book_appointment(patient_id=patient_id, slot_id="slot-unknown"), "unknown_slot")


# Reschedule an appointment.


def test_reschedule_appointment_moves_the_appointment_to_the_new_slot():
    appointment = load_data("appointments.json")[0]
    new_slot_id = open_slot_ids()[0]
    result = tools.reschedule_appointment(appointment_id=appointment["appointment_id"], new_slot_id=new_slot_id)
    assert result["ok"] is True
    assert result["appointment"]["appointment_id"] == appointment["appointment_id"]
    assert result["appointment"]["slot_id"] == new_slot_id
    assert result["previous_slot"]["slot_id"] == appointment["slot_id"]
    assert_json_encodable(result)
    open_now = [slot["slot_id"] for slot in tools.list_open_slots()["slots"]]
    assert appointment["slot_id"] in open_now
    assert new_slot_id not in open_now


def test_reschedule_unknown_appointment_returns_an_error_result():
    result = tools.reschedule_appointment(appointment_id="appointment-unknown", new_slot_id=open_slot_ids()[0])
    assert_error(result, "unknown_appointment")


def test_reschedule_to_a_taken_slot_returns_an_error_result():
    appointments = load_data("appointments.json")
    result = tools.reschedule_appointment(
        appointment_id=appointments[0]["appointment_id"], new_slot_id=appointments[1]["slot_id"]
    )
    assert_error(result, "slot_not_open")


def test_reschedule_to_an_unknown_slot_returns_an_error_result():
    appointment_id = load_data("appointments.json")[0]["appointment_id"]
    assert_error(tools.reschedule_appointment(appointment_id=appointment_id, new_slot_id="slot-unknown"), "unknown_slot")


# Cancel an appointment.


def test_cancel_appointment_removes_the_appointment_and_opens_the_slot():
    appointment = load_data("appointments.json")[0]
    result = tools.cancel_appointment(appointment_id=appointment["appointment_id"])
    assert result["ok"] is True
    assert result["cancelled_appointment"]["appointment_id"] == appointment["appointment_id"]
    assert result["cancelled_appointment"]["slot_id"] == appointment["slot_id"]
    assert_json_encodable(result)
    assert appointment["slot_id"] in [slot["slot_id"] for slot in tools.list_open_slots()["slots"]]
    again = tools.cancel_appointment(appointment_id=appointment["appointment_id"])
    assert_error(again, "unknown_appointment")


def test_cancel_unknown_appointment_returns_an_error_result():
    assert_error(tools.cancel_appointment(appointment_id="appointment-unknown"), "unknown_appointment")


# Read office facts.


def test_get_office_info_for_each_topic_returns_the_values_from_the_sample_data():
    office = load_data("office.json")
    hours = tools.get_office_info(topic="hours")
    assert hours["ok"] is True and hours["hours"] == office["hours"]
    address = tools.get_office_info(topic="address")
    assert address["office_name"] == office["office_name"]
    assert address["address"] == office["address"]
    assert address["phone"] == office["phone"]
    prices = tools.get_office_info(topic="prices")
    assert prices["prices"] == office["prices"]
    insurance = tools.get_office_info(topic="insurance")
    assert insurance["accepted_insurance"] == office["accepted_insurance"]
    for result in (hours, address, prices, insurance):
        assert_json_encodable(result)


def test_get_office_info_without_topic_returns_every_office_fact():
    result = tools.get_office_info()
    office = load_data("office.json")
    for key, value in office.items():
        assert result[key] == value


def test_get_office_info_with_unknown_topic_returns_an_error_result():
    result = tools.get_office_info(topic="parking")
    assert_error(result, "unknown_topic")
    for topic in ("hours", "address", "prices", "insurance"):
        assert topic in result["error"]


# Save a written summary for staff.


def test_save_staff_summary_keeps_the_summary_in_memory():
    patient = load_data("patients.json")[1]
    result = tools.save_staff_summary(
        summary="Caller asks about a billing question.",
        caller_name=full_name(patient),
        callback_number=patient["phone"],
        patient_id=patient["patient_id"],
    )
    assert result["ok"] is True
    assert isinstance(result["summary_id"], str) and result["summary_id"]
    assert_json_encodable(result)
    saved = tools.saved_summaries()
    assert len(saved) == 1
    assert saved[0]["summary_id"] == result["summary_id"]
    assert saved[0]["summary"] == "Caller asks about a billing question."
    assert saved[0]["caller_name"] == full_name(patient)
    assert saved[0]["callback_number"] == patient["phone"]
    assert saved[0]["patient_id"] == patient["patient_id"]


def test_save_staff_summary_without_optional_fields_is_accepted():
    result = tools.save_staff_summary(summary="Caller wants a call back from the office manager.")
    assert result["ok"] is True
    assert tools.saved_summaries()[0]["caller_name"] is None


def test_save_staff_summary_with_empty_text_returns_an_error_result():
    assert_error(tools.save_staff_summary(summary="  "), "invalid_argument")
    assert tools.saved_summaries() == []


def test_save_staff_summary_with_unknown_patient_returns_an_error_result():
    result = tools.save_staff_summary(summary="Question about an invoice.", patient_id="patient-unknown")
    assert_error(result, "unknown_patient")


# Write tools keep changes in memory. The data files on disk stay the same.


def test_write_tools_do_not_change_the_data_files_on_disk():
    before = data_file_hashes()
    appointments = load_data("appointments.json")
    patient_id = load_data("patients.json")[3]["patient_id"]
    free = open_slot_ids()
    assert tools.book_appointment(patient_id=patient_id, slot_id=free[0])["ok"] is True
    assert tools.reschedule_appointment(appointment_id=appointments[0]["appointment_id"], new_slot_id=free[1])["ok"]
    assert tools.cancel_appointment(appointment_id=appointments[1]["appointment_id"])["ok"] is True
    assert tools.save_staff_summary(summary="Caller asks for the office manager.")["ok"] is True
    assert data_file_hashes() == before


def test_reset_restores_the_sample_data_and_clears_the_summaries():
    appointment = load_data("appointments.json")[0]
    tools.cancel_appointment(appointment_id=appointment["appointment_id"])
    tools.save_staff_summary(summary="Caller asks for the office manager.")
    tools.reset()
    assert [slot["slot_id"] for slot in tools.list_open_slots()["slots"]] == open_slot_ids()
    assert tools.saved_summaries() == []


def test_changing_a_returned_result_does_not_change_the_stored_data():
    result = tools.get_office_info(topic="hours")
    result["hours"].clear()
    assert tools.get_office_info(topic="hours")["hours"] == load_data("office.json")["hours"]
