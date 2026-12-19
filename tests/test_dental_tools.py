"""Tests for the dental tools: the OfficeStore in sectors/dental/tools.py with the code in receptionist/tools/office_store.py.

Each test reads the expected values from the JSON files in sectors/dental/data/.
No test writes an office fact into the test code.
No test sends a request over the network.
"""

import hashlib
import json
from datetime import datetime
from pathlib import Path

import pytest

from receptionist import clock
from receptionist.tools.slots import build_slots
from sectors.dental.tools import STORE

DATA_FOLDER = Path(__file__).resolve().parents[1] / "sectors" / "dental" / "data"

# 2026-12-14 is a Monday. The fixture sets the clock to this time before the tools load the sample data.
NOW = datetime(2026, 12, 14, 7, 0)


def load_data(file_name):
    return json.loads((DATA_FOLDER / file_name).read_text(encoding="utf-8"))


def data_file_hashes():
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(DATA_FOLDER.glob("*.json"))}


def full_name(patient):
    return f"{patient['first_name']} {patient['last_name']}"


def expected_slots():
    """Return the slots with dates, from the slot templates in slots.json and the clock time NOW."""
    return build_slots(load_data("slots.json"), load_data("office.json")["hours"], NOW)


def open_slot_ids():
    taken = {appointment["slot_id"] for appointment in load_data("appointments.json")}
    return [slot["slot_id"] for slot in expected_slots() if slot["slot_id"] not in taken]


def assert_json_encodable(result):
    assert json.loads(json.dumps(result)) == result


def assert_error(result, error_code):
    assert result["ok"] is False
    assert result["error_code"] == error_code
    assert isinstance(result["error"], str) and result["error"]
    assert_json_encodable(result)


@pytest.fixture(autouse=True)
def fresh_store(monkeypatch):
    """Set the clock to NOW. Reload the sample data into memory before each test and after each test."""
    monkeypatch.setattr(clock, "now", lambda: NOW)
    STORE.reset()
    yield
    STORE.reset()


# The tools read the sample data from sectors/dental/data/.


def test_data_folder_is_the_dental_data_folder():
    assert Path(STORE.data_folder).resolve() == DATA_FOLDER


# Find a patient by name and date of birth.


def test_find_patient_by_full_name_and_date_of_birth_returns_the_patient_from_the_sample_data():
    patient = load_data("patients.json")[0]
    result = STORE.find_patient(name=full_name(patient), date_of_birth=patient["date_of_birth"])
    assert result["ok"] is True
    assert [match["patient_id"] for match in result["patients"]] == [patient["patient_id"]]
    match = result["patients"][0]
    assert match["name"] == full_name(patient)
    assert match["date_of_birth"] == patient["date_of_birth"]
    assert match["phone"] == patient["phone"]
    assert_json_encodable(result)


def test_find_patient_ignores_letter_case_and_extra_spaces():
    patient = load_data("patients.json")[0]
    result = STORE.find_patient(name=f"  {full_name(patient).upper()}  ", date_of_birth=patient["date_of_birth"])
    assert [match["patient_id"] for match in result["patients"]] == [patient["patient_id"]]


def test_find_patient_returns_only_the_family_member_with_the_date_of_birth():
    patients = load_data("patients.json")
    last_name = patients[1]["last_name"]
    family = [patient for patient in patients if patient["last_name"] == last_name]
    assert len(family) >= 2
    for patient in family:
        result = STORE.find_patient(name=full_name(patient), date_of_birth=patient["date_of_birth"])
        assert [match["patient_id"] for match in result["patients"]] == [patient["patient_id"]]


def test_find_patient_lists_the_appointments_of_the_patient():
    appointment = load_data("appointments.json")[0]
    patient = next(p for p in load_data("patients.json") if p["patient_id"] == appointment["patient_id"])
    slot = next(s for s in expected_slots() if s["slot_id"] == appointment["slot_id"])
    result = STORE.find_patient(name=full_name(patient), date_of_birth=patient["date_of_birth"])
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


def test_find_patient_returns_the_same_error_whichever_detail_is_wrong():
    patient, other = load_data("patients.json")[:2]
    birth = patient["date_of_birth"]
    wrong_name = STORE.find_patient(name="Nobody Unknownperson", date_of_birth=birth)
    wrong_birth = STORE.find_patient(name=full_name(patient), date_of_birth="1985-04-13")
    birth_of_another_patient = STORE.find_patient(name=full_name(patient), date_of_birth=other["date_of_birth"])
    both_wrong = STORE.find_patient(name="Nobody Unknownperson", date_of_birth="1985-04-13")
    assert_error(wrong_name, "unknown_patient")
    assert wrong_name == wrong_birth == birth_of_another_patient == both_wrong


def test_find_patient_needs_the_first_name_and_the_last_name():
    patient = load_data("patients.json")[0]
    for name in (patient["first_name"], patient["last_name"], f"{patient['first_name']} {patient['first_name']}"):
        assert_error(STORE.find_patient(name=name, date_of_birth=patient["date_of_birth"]), "unknown_patient")


def test_find_patient_with_empty_name_returns_an_error_result():
    assert_error(STORE.find_patient(name="   ", date_of_birth="1985-04-12"), "invalid_argument")


@pytest.mark.parametrize("date_of_birth", ["April 12 1985", "", None])
def test_find_patient_with_a_wrong_date_format_returns_an_error_result(date_of_birth):
    assert_error(STORE.find_patient(name="Maria Gonzalez", date_of_birth=date_of_birth), "invalid_date")


# List open appointment slots.


def test_list_open_slots_returns_every_slot_without_an_appointment():
    result = STORE.list_open_slots()
    assert result["ok"] is True
    assert [slot["slot_id"] for slot in result["slots"]] == open_slot_ids()
    slots_by_id = {slot["slot_id"]: slot for slot in expected_slots()}
    for slot in result["slots"]:
        assert slot == slots_by_id[slot["slot_id"]]
    assert_json_encodable(result)


def test_list_open_slots_for_one_date_returns_only_the_open_slots_on_that_date():
    first_open = next(s for s in expected_slots() if s["slot_id"] in open_slot_ids())
    date = first_open["start"][:10]
    expected = [
        slot["slot_id"]
        for slot in expected_slots()
        if slot["slot_id"] in open_slot_ids() and slot["start"].startswith(date)
    ]
    result = STORE.list_open_slots(date=date)
    assert [slot["slot_id"] for slot in result["slots"]] == expected
    assert result["date"] == date


def test_list_open_slots_with_wrong_date_format_returns_an_error_result():
    assert_error(STORE.list_open_slots(date="next Tuesday"), "invalid_date")


def test_the_open_slots_start_from_today():
    starts = [slot["start"] for slot in STORE.list_open_slots()["slots"]]
    assert starts == sorted(starts)
    # The office is open on Monday NOW, so the first open slot is on the date of NOW.
    assert starts[0][:10] == NOW.date().isoformat()


def test_the_open_slots_move_with_the_date_of_the_clock(monkeypatch):
    later = datetime(2027, 6, 7, 7, 0)
    monkeypatch.setattr(clock, "now", lambda: later)
    STORE.reset()
    starts = [slot["start"] for slot in STORE.list_open_slots()["slots"]]
    assert all(start > later.isoformat() for start in starts)
    assert starts[0][:10] == later.date().isoformat()


def test_a_slot_that_has_started_is_not_listed_and_cannot_be_booked(monkeypatch):
    first = next(slot for slot in expected_slots() if slot["slot_id"] in open_slot_ids())
    monkeypatch.setattr(clock, "now", lambda: datetime.fromisoformat(first["start"]))
    assert first["slot_id"] not in [slot["slot_id"] for slot in STORE.list_open_slots()["slots"]]
    patient_id = load_data("patients.json")[3]["patient_id"]
    assert_error(STORE.book_appointment(patient_id=patient_id, slot_id=first["slot_id"]), "slot_started")


# Create a new patient.

NEW_PATIENT = {"first_name": "Ana", "last_name": "Testcaller", "date_of_birth": "1990-05-17", "phone": "555-0199"}


def test_create_patient_adds_a_patient_that_find_patient_returns():
    result = STORE.create_patient(**NEW_PATIENT)
    assert result["ok"] is True
    patient = result["patient"]
    assert patient["name"] == "Ana Testcaller"
    assert patient["date_of_birth"] == "1990-05-17" and patient["phone"] == "555-0199"
    existing_ids = {item["patient_id"] for item in load_data("patients.json")}
    assert patient["patient_id"] not in existing_ids
    found = STORE.find_patient(name="ana testcaller", date_of_birth=NEW_PATIENT["date_of_birth"])
    assert [match["patient_id"] for match in found["patients"]] == [patient["patient_id"]]
    assert_json_encodable(result)


def test_a_new_patient_can_book_an_appointment():
    patient_id = STORE.create_patient(**NEW_PATIENT)["patient"]["patient_id"]
    booked = STORE.book_appointment(patient_id=patient_id, slot_id=open_slot_ids()[0], reason="First visit")
    assert booked["ok"] is True and booked["appointment"]["patient_name"] == "Ana Testcaller"


def test_create_patient_gives_each_new_patient_a_new_id():
    first = STORE.create_patient(**NEW_PATIENT)["patient"]["patient_id"]
    second = STORE.create_patient(**{**NEW_PATIENT, "first_name": "Ben"})["patient"]["patient_id"]
    assert first != second


def test_create_patient_for_an_existing_patient_names_find_patient_and_no_patient_id():
    patient = load_data("patients.json")[0]
    result = STORE.create_patient(
        first_name=patient["first_name"].upper(),
        last_name=patient["last_name"],
        date_of_birth=patient["date_of_birth"],
        phone="555-0100",
    )
    assert_error(result, "patient_exists")
    assert patient["patient_id"] not in result["error"] and "find_patient" in result["error"]
    assert len(STORE.find_patient(name=full_name(patient), date_of_birth=patient["date_of_birth"])["patients"]) == 1


@pytest.mark.parametrize("field", ["first_name", "last_name", "phone"])
def test_create_patient_with_an_empty_field_returns_an_error_result(field):
    assert_error(STORE.create_patient(**{**NEW_PATIENT, field: "  "}), "invalid_argument")


@pytest.mark.parametrize("date_of_birth", ["17 May 1990", "1990-13-01", ""])
def test_create_patient_with_a_wrong_date_of_birth_returns_an_error_result(date_of_birth):
    assert_error(STORE.create_patient(**{**NEW_PATIENT, "date_of_birth": date_of_birth}), "invalid_date")


def test_create_patient_with_a_date_of_birth_after_today_returns_an_error_result():
    assert_error(STORE.create_patient(**{**NEW_PATIENT, "date_of_birth": "2026-12-15"}), "invalid_date")


def test_reset_removes_the_created_patients():
    STORE.create_patient(**NEW_PATIENT)
    STORE.reset()
    assert_error(STORE.find_patient(name="Ana Testcaller", date_of_birth=NEW_PATIENT["date_of_birth"]), "unknown_patient")


# Book an appointment.


def test_book_appointment_in_an_open_slot_creates_the_appointment_in_memory():
    patient = load_data("patients.json")[3]
    slot_id = open_slot_ids()[0]
    result = STORE.book_appointment(patient_id=patient["patient_id"], slot_id=slot_id, reason="Checkup")
    assert result["ok"] is True
    appointment = result["appointment"]
    assert appointment["patient_id"] == patient["patient_id"]
    assert appointment["patient_name"] == full_name(patient)
    assert appointment["slot_id"] == slot_id
    assert appointment["reason"] == "Checkup"
    assert_json_encodable(result)
    assert slot_id not in [slot["slot_id"] for slot in STORE.list_open_slots()["slots"]]
    found = STORE.find_patient(name=full_name(patient), date_of_birth=patient["date_of_birth"])["patients"][0]["appointments"]
    assert [item["appointment_id"] for item in found] == [appointment["appointment_id"]]


def test_book_appointment_gives_each_new_appointment_a_new_id():
    patient_id = load_data("patients.json")[3]["patient_id"]
    first_slot, second_slot = open_slot_ids()[:2]
    first = STORE.book_appointment(patient_id=patient_id, slot_id=first_slot)
    second = STORE.book_appointment(patient_id=patient_id, slot_id=second_slot)
    existing_ids = {appointment["appointment_id"] for appointment in load_data("appointments.json")}
    new_ids = {first["appointment"]["appointment_id"], second["appointment"]["appointment_id"]}
    assert len(new_ids) == 2
    assert not new_ids & existing_ids


def test_book_appointment_for_unknown_patient_returns_an_error_result():
    result = STORE.book_appointment(patient_id="patient-unknown", slot_id=open_slot_ids()[0])
    assert_error(result, "unknown_patient")
    assert [slot["slot_id"] for slot in STORE.list_open_slots()["slots"]] == open_slot_ids()


def test_book_appointment_in_a_taken_slot_returns_an_error_result():
    patient_id = load_data("patients.json")[3]["patient_id"]
    taken_slot_id = load_data("appointments.json")[0]["slot_id"]
    assert_error(STORE.book_appointment(patient_id=patient_id, slot_id=taken_slot_id), "slot_not_open")


def test_book_appointment_in_an_unknown_slot_returns_an_error_result():
    patient_id = load_data("patients.json")[3]["patient_id"]
    assert_error(STORE.book_appointment(patient_id=patient_id, slot_id="slot-unknown"), "unknown_slot")


# Reschedule an appointment.


def test_reschedule_appointment_moves_the_appointment_to_the_new_slot():
    appointment = load_data("appointments.json")[0]
    new_slot_id = open_slot_ids()[0]
    result = STORE.reschedule_appointment(appointment_id=appointment["appointment_id"], new_slot_id=new_slot_id)
    assert result["ok"] is True
    assert result["appointment"]["appointment_id"] == appointment["appointment_id"]
    assert result["appointment"]["slot_id"] == new_slot_id
    assert result["previous_slot"]["slot_id"] == appointment["slot_id"]
    assert_json_encodable(result)
    open_now = [slot["slot_id"] for slot in STORE.list_open_slots()["slots"]]
    assert appointment["slot_id"] in open_now
    assert new_slot_id not in open_now


def test_reschedule_unknown_appointment_returns_an_error_result():
    result = STORE.reschedule_appointment(appointment_id="appointment-unknown", new_slot_id=open_slot_ids()[0])
    assert_error(result, "unknown_appointment")


def test_reschedule_to_a_taken_slot_returns_an_error_result():
    appointments = load_data("appointments.json")
    result = STORE.reschedule_appointment(
        appointment_id=appointments[0]["appointment_id"], new_slot_id=appointments[1]["slot_id"]
    )
    assert_error(result, "slot_not_open")


def test_reschedule_to_an_unknown_slot_returns_an_error_result():
    appointment_id = load_data("appointments.json")[0]["appointment_id"]
    assert_error(STORE.reschedule_appointment(appointment_id=appointment_id, new_slot_id="slot-unknown"), "unknown_slot")


# Cancel an appointment.


def test_cancel_appointment_removes_the_appointment_and_opens_the_slot():
    appointment = load_data("appointments.json")[0]
    result = STORE.cancel_appointment(appointment_id=appointment["appointment_id"])
    assert result["ok"] is True
    assert result["cancelled_appointment"]["appointment_id"] == appointment["appointment_id"]
    assert result["cancelled_appointment"]["slot_id"] == appointment["slot_id"]
    assert_json_encodable(result)
    assert appointment["slot_id"] in [slot["slot_id"] for slot in STORE.list_open_slots()["slots"]]
    again = STORE.cancel_appointment(appointment_id=appointment["appointment_id"])
    assert_error(again, "unknown_appointment")


def test_cancel_unknown_appointment_returns_an_error_result():
    assert_error(STORE.cancel_appointment(appointment_id="appointment-unknown"), "unknown_appointment")


# Read office facts.


def test_get_office_info_for_each_topic_returns_the_values_from_the_sample_data():
    office = load_data("office.json")
    hours = STORE.get_office_info(topic="hours")
    assert hours["ok"] is True and hours["hours"] == office["hours"]
    address = STORE.get_office_info(topic="address")
    assert address["office_name"] == office["office_name"]
    assert address["address"] == office["address"]
    assert address["phone"] == office["phone"]
    prices = STORE.get_office_info(topic="prices")
    assert prices["prices"] == office["prices"]
    insurance = STORE.get_office_info(topic="insurance")
    assert insurance["accepted_insurance"] == office["accepted_insurance"]
    for result in (hours, address, prices, insurance):
        assert_json_encodable(result)


def test_get_office_info_without_topic_returns_every_office_fact():
    result = STORE.get_office_info()
    office = load_data("office.json")
    for key, value in office.items():
        assert result[key] == value


def test_get_office_info_with_unknown_topic_returns_an_error_result():
    result = STORE.get_office_info(topic="parking")
    assert_error(result, "unknown_topic")
    for topic in ("hours", "address", "prices", "insurance"):
        assert topic in result["error"]


# Save a written summary for staff.


def test_save_staff_summary_keeps_the_summary_in_memory():
    patient = load_data("patients.json")[1]
    result = STORE.save_staff_summary(
        summary="Caller asks about a billing question.",
        caller_name=full_name(patient),
        callback_number=patient["phone"],
        patient_id=patient["patient_id"],
    )
    assert result["ok"] is True
    assert isinstance(result["summary_id"], str) and result["summary_id"]
    assert_json_encodable(result)
    saved = STORE.saved_summaries()
    assert len(saved) == 1
    assert saved[0]["summary_id"] == result["summary_id"]
    assert saved[0]["summary"] == "Caller asks about a billing question."
    assert saved[0]["caller_name"] == full_name(patient)
    assert saved[0]["callback_number"] == patient["phone"]
    assert saved[0]["patient_id"] == patient["patient_id"]


def test_save_staff_summary_without_optional_fields_is_accepted():
    result = STORE.save_staff_summary(summary="Caller wants a call back from the office manager.")
    assert result["ok"] is True
    assert STORE.saved_summaries()[0]["caller_name"] is None


def test_save_staff_summary_with_empty_text_returns_an_error_result():
    assert_error(STORE.save_staff_summary(summary="  "), "invalid_argument")
    assert STORE.saved_summaries() == []


def test_save_staff_summary_with_unknown_patient_returns_an_error_result():
    result = STORE.save_staff_summary(summary="Question about an invoice.", patient_id="patient-unknown")
    assert_error(result, "unknown_patient")


# Write tools keep changes in memory. The data files on disk stay the same.


def test_write_tools_do_not_change_the_data_files_on_disk():
    before = data_file_hashes()
    appointments = load_data("appointments.json")
    patient_id = load_data("patients.json")[3]["patient_id"]
    free = open_slot_ids()
    assert STORE.book_appointment(patient_id=patient_id, slot_id=free[0])["ok"] is True
    assert STORE.reschedule_appointment(appointment_id=appointments[0]["appointment_id"], new_slot_id=free[1])["ok"]
    assert STORE.cancel_appointment(appointment_id=appointments[1]["appointment_id"])["ok"] is True
    assert STORE.save_staff_summary(summary="Caller asks for the office manager.")["ok"] is True
    assert STORE.create_patient(**NEW_PATIENT)["ok"] is True
    assert data_file_hashes() == before


def test_reset_restores_the_sample_data_and_clears_the_summaries():
    appointment = load_data("appointments.json")[0]
    STORE.cancel_appointment(appointment_id=appointment["appointment_id"])
    STORE.save_staff_summary(summary="Caller asks for the office manager.")
    STORE.reset()
    assert [slot["slot_id"] for slot in STORE.list_open_slots()["slots"]] == open_slot_ids()
    assert STORE.saved_summaries() == []


def test_changing_a_returned_result_does_not_change_the_stored_data():
    result = STORE.get_office_info(topic="hours")
    result["hours"].clear()
    assert STORE.get_office_info(topic="hours")["hours"] == load_data("office.json")["hours"]
