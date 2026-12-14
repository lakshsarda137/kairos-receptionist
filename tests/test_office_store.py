"""Tests for receptionist/tools/office_store.py and for the refill tool of the primary care sector.

Each test reads the expected values from the JSON files of a sector data folder.
No test sends a request over the network.
"""

import hashlib
import json

import pytest

from receptionist.tools.office_store import OfficeStore
from sectors.dental import tools as dental_tools
from sectors.primary_care import tools as primary_care_tools

STORES = {"dental": dental_tools.STORE, "primary_care": primary_care_tools.STORE}


def load_data(store: OfficeStore, file_name: str):
    return json.loads((store.data_folder / file_name).read_text(encoding="utf-8"))


def data_file_hashes(store: OfficeStore):
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(store.data_folder.glob("*.json"))}


def open_slot_ids(store: OfficeStore):
    taken = {appointment["slot_id"] for appointment in load_data(store, "appointments.json")}
    return [slot["slot_id"] for slot in load_data(store, "slots.json") if slot["slot_id"] not in taken]


@pytest.fixture(autouse=True)
def fresh_stores():
    for store in STORES.values():
        store.reset()
    yield
    for store in STORES.values():
        store.reset()


@pytest.fixture(params=list(STORES))
def store(request):
    return STORES[request.param]


def test_each_sector_store_reads_its_own_data_folder():
    assert dental_tools.STORE.data_folder != primary_care_tools.STORE.data_folder
    dental_name = dental_tools.STORE.get_office_info("address")["office_name"]
    primary_care_name = primary_care_tools.STORE.get_office_info("address")["office_name"]
    assert dental_name == load_data(dental_tools.STORE, "office.json")["office_name"]
    assert primary_care_name == load_data(primary_care_tools.STORE, "office.json")["office_name"]
    assert dental_name != primary_care_name


def test_find_patient_returns_the_patient_from_the_sample_data(store):
    patient = load_data(store, "patients.json")[0]
    result = store.find_patient(f"{patient['first_name']} {patient['last_name']}")
    assert result["ok"] is True
    assert [match["patient_id"] for match in result["patients"]] == [patient["patient_id"]]


def test_book_then_cancel_changes_the_open_slots_and_no_data_file(store):
    before = data_file_hashes(store)
    patient = load_data(store, "patients.json")[0]
    slot_id = open_slot_ids(store)[0]
    booked = store.book_appointment(patient["patient_id"], slot_id, "Checkup")
    assert booked["ok"] is True
    assert slot_id not in [slot["slot_id"] for slot in store.list_open_slots()["slots"]]
    cancelled = store.cancel_appointment(booked["appointment"]["appointment_id"])
    assert cancelled["ok"] is True
    assert slot_id in [slot["slot_id"] for slot in store.list_open_slots()["slots"]]
    assert data_file_hashes(store) == before


def test_a_booking_in_one_sector_does_not_change_the_other_sector():
    dental = dental_tools.STORE
    primary_care = primary_care_tools.STORE
    slot_id = open_slot_ids(dental)[0]
    assert slot_id in open_slot_ids(primary_care)
    patient_id = load_data(dental, "patients.json")[0]["patient_id"]
    assert dental.book_appointment(patient_id, slot_id)["ok"] is True
    assert slot_id in [slot["slot_id"] for slot in primary_care.list_open_slots()["slots"]]


def test_an_unknown_office_topic_returns_an_error(store):
    result = store.get_office_info("parking")
    assert result["ok"] is False
    assert result["error_code"] == "unknown_topic"


def test_save_staff_summary_is_kept_until_reset(store):
    assert store.save_staff_summary("The caller needs a call back.")["ok"] is True
    assert len(store.saved_summaries()) == 1
    store.reset()
    assert store.saved_summaries() == []


# The refill tool of the primary care sector.


def test_refill_request_is_saved_for_review_and_not_approved():
    patient_id = load_data(primary_care_tools.STORE, "patients.json")[0]["patient_id"]
    result = primary_care_tools.request_prescription_refill(patient_id, " lisinopril 10 mg ", "Main Street Pharmacy")
    assert result["ok"] is True
    assert result["saved"]["medication"] == "lisinopril 10 mg"
    assert result["saved"]["status"] == "waiting_for_clinician_review"
    assert "not an approval" in result["note"]
    assert [request["request_id"] for request in primary_care_tools.STORE.saved_requests("refill")] == [result["request_id"]]
    assert json.loads(json.dumps(result)) == result


def test_refill_request_for_an_unknown_patient_is_rejected():
    result = primary_care_tools.request_prescription_refill("patient-999", "lisinopril", "Main Street Pharmacy")
    assert result["ok"] is False
    assert result["error_code"] == "unknown_patient"
    assert primary_care_tools.STORE.saved_requests("refill") == []


@pytest.mark.parametrize("medication, pharmacy", [("", "Main Street Pharmacy"), ("lisinopril", "  ")])
def test_refill_request_with_an_empty_field_is_rejected(medication, pharmacy):
    patient_id = load_data(primary_care_tools.STORE, "patients.json")[0]["patient_id"]
    result = primary_care_tools.request_prescription_refill(patient_id, medication, pharmacy)
    assert result["ok"] is False
    assert result["error_code"] == "invalid_argument"
