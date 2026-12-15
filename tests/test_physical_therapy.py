"""Tests for the physical therapy sector: the referral check and the series booking.

The tests read the expected values from the JSON files in sectors/physical_therapy/data/.
No test sends a request over the network.
"""

import json
from datetime import datetime

import pytest

from receptionist import clock
from receptionist.tools import load_tools
from sectors.physical_therapy import tools as pt
from sectors.physical_therapy.tools import MAX_SERIES_VISITS, STORE

# 2026-12-14 is a Monday. The fixture sets the clock to this time before the store loads the sample data.
NOW = datetime(2026, 12, 14, 7, 0)

REFERRALS = {item["patient_id"]: item for item in json.loads(pt.REFERRALS_FILE.read_text(encoding="utf-8"))}
VALID = "patient-1"
VALID_WITH_A_VISIT = "patient-2"
EXPIRED = "patient-3"
NO_REFERRAL = "patient-4"


@pytest.fixture(autouse=True)
def fresh_store(monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: NOW)
    STORE.reset()
    yield
    STORE.reset()


def appointment_count() -> int:
    with STORE.lock:
        return len(STORE.store()["appointments"])


def series(count: int = 4) -> list[str]:
    result = pt.find_series_slots("2026-12-15", ["Tuesday", "Thursday"], count, "17:00")
    return [visit["slot_id"] for visit in result["visits"]]


def test_the_sample_data_has_each_referral_state():
    assert pt.check_referral(VALID)["valid"] is True
    assert pt.check_referral(EXPIRED)["valid"] is False
    assert pt.check_referral(EXPIRED)["note"] == pt.EXPIRED_NOTE
    assert pt.check_referral(NO_REFERRAL) == {"ok": True, "has_referral": False, "valid": False, "note": pt.NO_REFERRAL_NOTE}


def test_the_visits_left_are_the_approved_visits_minus_the_booked_visits():
    referral = pt.check_referral(VALID_WITH_A_VISIT)["referral"]
    assert referral["visits_approved"] == REFERRALS[VALID_WITH_A_VISIT]["visits_approved"]
    assert referral["visits_booked"] == 1
    assert referral["visits_left"] == referral["visits_approved"] - 1


def test_an_unknown_patient_id_returns_an_error():
    assert pt.check_referral("patient-99")["error_code"] == "unknown_patient"


@pytest.mark.parametrize("patient_id, error_code", [(NO_REFERRAL, "no_referral"), (EXPIRED, "referral_not_valid")])
def test_the_booking_tools_refuse_a_patient_without_a_valid_referral(patient_id, error_code):
    slot_id = STORE.list_open_slots()["slots"][0]["slot_id"]
    assert pt.book_appointment(patient_id, slot_id)["error_code"] == error_code
    assert pt.book_visit_series(patient_id, series())["error_code"] == error_code
    assert appointment_count() == 1


def test_the_book_appointment_tool_of_the_adapter_checks_the_referral():
    tools = load_tools("sectors.physical_therapy.adapter")
    slot_id = STORE.list_open_slots()["slots"][0]["slot_id"]
    assert tools.get("book_appointment").function(NO_REFERRAL, slot_id)["error_code"] == "no_referral"
    assert tools.get("book_appointment").function(VALID, slot_id)["ok"] is True
    assert {"check_referral", "find_series_slots", "book_visit_series"} <= set(tools.names())
    assert tools.get("book_visit_series").is_write and not tools.get("find_series_slots").is_write


def test_find_series_slots_gives_one_visit_on_each_chosen_weekday_near_the_time():
    result = pt.find_series_slots("2026-12-15", ["tuesday", "Thursday"], 6, "17:00")
    assert result["complete"] is True
    days = [datetime.fromisoformat(visit["start"]) for visit in result["visits"]]
    assert [day.strftime("%A") for day in days] == ["Tuesday", "Thursday"] * 3
    assert len({day.date() for day in days}) == 6
    assert all(day.hour in (16, 17, 18) for day in days)


def test_find_series_slots_reports_a_short_series_when_the_slots_end():
    result = pt.find_series_slots("2026-12-15", ["Monday"], MAX_SERIES_VISITS)
    assert result["complete"] is False
    assert len(result["visits"]) < MAX_SERIES_VISITS
    assert "note" in result


@pytest.mark.parametrize(
    "arguments",
    [
        {"first_date": "next week", "weekdays": ["Monday"], "count": 2},
        {"first_date": "2026-12-15", "weekdays": ["Funday"], "count": 2},
        {"first_date": "2026-12-15", "weekdays": ["Monday"], "count": MAX_SERIES_VISITS + 1},
        {"first_date": "2026-12-15", "weekdays": ["Monday"], "count": 2, "preferred_time": "five"},
    ],
)
def test_find_series_slots_rejects_a_wrong_argument(arguments):
    assert pt.find_series_slots(**arguments)["ok"] is False


def test_book_visit_series_books_every_visit_in_one_call():
    slot_ids = series(4)
    result = pt.book_visit_series(VALID, slot_ids, "Lower back pain")
    assert result["ok"] is True
    assert sorted(visit["slot_id"] for visit in result["appointments"]) == sorted(slot_ids)
    assert pt.check_referral(VALID)["referral"]["visits_left"] == REFERRALS[VALID]["visits_approved"] - 4
    open_ids = {slot["slot_id"] for slot in STORE.list_open_slots()["slots"]}
    assert not open_ids & set(slot_ids)


def test_book_visit_series_books_no_visit_when_one_slot_is_taken():
    slot_ids = series(4)
    assert pt.book_appointment(VALID_WITH_A_VISIT, slot_ids[2])["ok"] is True
    before = appointment_count()
    result = pt.book_visit_series(VALID, slot_ids)
    assert result["error_code"] == "slot_not_open"
    assert result["error"].startswith("No visit was booked.")
    assert appointment_count() == before


def test_book_visit_series_refuses_more_visits_than_the_referral_has_left():
    visits_left = pt.check_referral(VALID)["referral"]["visits_left"]
    slot_ids = [visit["slot_id"] for visit in pt.find_series_slots("2026-12-15", ["Monday", "Tuesday", "Wednesday"], visits_left + 1)["visits"]]
    assert len(slot_ids) == visits_left + 1
    assert pt.book_visit_series(VALID, slot_ids)["error_code"] == "too_many_visits"
    assert appointment_count() == 1


def test_book_visit_series_refuses_two_visits_on_one_day():
    slots = STORE.list_open_slots("2026-12-15")["slots"]
    result = pt.book_visit_series(VALID, [slots[0]["slot_id"], slots[1]["slot_id"]])
    assert result["error_code"] == "two_visits_on_one_day"


def test_the_series_booking_is_a_write_that_needs_the_callers_yes():
    """The delegation runner asks for a confirmation before each write tool. book_visit_series is a write tool."""
    tools = load_tools("sectors.physical_therapy.adapter")
    assert "book_visit_series" in tools.write_names()
    assert "check_referral" not in tools.write_names()
