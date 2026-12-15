"""The tool store and the referral and visit series tools of the physical therapy sector.

STORE holds the physical therapy sample data from sectors/physical_therapy/data/ in memory.
The office tool functions are in receptionist/tools/office_store.py. The functions are the same for every sector.

Two rules make the physical therapy sector different from the other sectors:

1. A patient needs a valid doctor's referral before any visit is booked. book_appointment() and
   book_visit_series() in this file check the referral in code, so the backend model cannot book without one.
   A referral is valid when the referral has not expired and has visits left.
   The visits left are the approved visits minus the appointments of the patient in the store.
2. A caller can book a series of visits in one call. find_series_slots() finds one open slot on each
   chosen weekday, week after week. book_visit_series() books every visit of the series or no visit.

referrals.json has one record for each referral. expires_in_days counts days from today,
so a sample referral keeps its state on every day, as the sample slots do (receptionist/tools/slots.py).
A negative value marks a referral that has expired.
"""

from __future__ import annotations

import json
from datetime import date as Date
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

from receptionist import clock
from receptionist.clock import WEEKDAY_NAMES
from receptionist.tools.office_store import OfficeStore, error_result

DATA_FOLDER = Path(__file__).resolve().parent / "data"
REFERRALS_FILE = DATA_FOLDER / "referrals.json"

STORE = OfficeStore(DATA_FOLDER)

# The most visits that one series can book. A longer plan of care is booked in more than one call.
MAX_SERIES_VISITS = 12

NO_REFERRAL_NOTE = (
    "Book no visit. Tell the caller that the practice needs a doctor's referral before the first visit. "
    "Ask the caller to have the doctor send the referral to the practice. Offer to give the staff a message."
)
EXPIRED_NOTE = (
    "The referral has expired. Book no visit. Tell the caller that the practice needs a new referral from the doctor. "
    "Offer to give the staff a message."
)
NO_VISITS_LEFT_NOTE = (
    "The referral has no visits left. Book no visit. Tell the caller that the doctor must approve more visits. "
    "Offer to give the staff a message."
)


def _read_referrals() -> list[dict[str, Any]]:
    with open(REFERRALS_FILE, encoding="utf-8") as file:
        return json.load(file)


def referral_status(patient_id: str) -> dict[str, Any]:
    """Return the referral state of a patient: the referral fields, the expiry date and the visits left.

    Returns an error result for an unknown patient ID. With no referral, "has_referral" is False.
    """
    today = clock.now().date()
    with STORE.lock:
        state = STORE.store()
        if not STORE.patient_exists(state, patient_id):
            return STORE.unknown_patient_id(patient_id)
        booked = sum(1 for appointment in state["appointments"] if appointment["patient_id"] == patient_id)
    referrals = [referral for referral in _read_referrals() if referral["patient_id"] == patient_id]
    if not referrals:
        return {"ok": True, "has_referral": False, "valid": False, "note": NO_REFERRAL_NOTE}
    referral = max(referrals, key=lambda item: item["expires_in_days"])
    expires = today + timedelta(days=referral["expires_in_days"])
    visits_left = max(referral["visits_approved"] - booked, 0)
    result = {
        "ok": True,
        "has_referral": True,
        "valid": expires >= today and visits_left > 0,
        "referral": {
            "referral_id": referral["referral_id"],
            "referring_provider": referral["referring_provider"],
            "reason": referral["reason"],
            "expires": expires.isoformat(),
            "visits_approved": referral["visits_approved"],
            "visits_booked": booked,
            "visits_left": visits_left,
        },
    }
    if expires < today:
        result["note"] = EXPIRED_NOTE
    elif visits_left == 0:
        result["note"] = NO_VISITS_LEFT_NOTE
    return result


def check_referral(patient_id: str) -> dict[str, Any]:
    """The tool function: return the referral state of the patient."""
    return referral_status(patient_id)


def _referral_error(patient_id: str, visits: int) -> dict[str, Any] | None:
    """Return an error result when the patient cannot book the number of visits. Return None when the booking may go on."""
    status = referral_status(patient_id)
    if not status["ok"]:
        return status
    if not status["has_referral"]:
        return error_result("no_referral", "The patient has no doctor's referral. " + NO_REFERRAL_NOTE)
    referral = status["referral"]
    if not status["valid"]:
        return error_result("referral_not_valid", status["note"])
    if visits > referral["visits_left"]:
        return error_result(
            "too_many_visits",
            f"The referral has {referral['visits_left']} visits left. Book at most {referral['visits_left']} visits. "
            "Ask the caller whether to book fewer visits.",
        )
    return None


def book_appointment(patient_id: str, slot_id: str, reason: str | None = None) -> dict[str, Any]:
    """Book one visit after the referral check."""
    error = _referral_error(patient_id, 1)
    if error:
        return error
    return STORE.book_appointment(patient_id, slot_id, reason)


def book_visit_series(patient_id: str, slot_ids: list[str], reason: str | None = None) -> dict[str, Any]:
    """Book every visit of a series after the referral check. Books every visit or no visit."""
    if not isinstance(slot_ids, list) or not slot_ids:
        return error_result("invalid_argument", "slot_ids must be a list of slot IDs from find_series_slots.")
    if len(slot_ids) > MAX_SERIES_VISITS:
        return error_result(
            "too_many_visits", f"A series has at most {MAX_SERIES_VISITS} visits. Book the first {MAX_SERIES_VISITS} visits."
        )
    error = _referral_error(patient_id, len(slot_ids))
    if error:
        return error
    with STORE.lock:
        starts = {slot["slot_id"]: slot["start"] for slot in STORE.store()["slots"]}
    days = [starts[slot_id][:10] for slot_id in slot_ids if slot_id in starts]
    if len(set(days)) != len(days):
        return error_result("two_visits_on_one_day", "Two slots are on the same day. A series has at most one visit each day.")
    return STORE.book_appointments(patient_id, slot_ids, reason)


def find_series_slots(first_date: str, weekdays: list[str], count: int, preferred_time: str | None = None) -> dict[str, Any]:
    """Find one open slot on each chosen weekday from first_date on, until the series has count visits.

    On each day, the function takes the open slot that starts nearest to preferred_time, or the earliest open slot.
    """
    try:
        first = Date.fromisoformat(first_date)
    except (TypeError, ValueError):
        return error_result("invalid_date", f"The date '{first_date}' is not in the format YYYY-MM-DD.")
    if not isinstance(weekdays, list) or not weekdays:
        return error_result("invalid_argument", "weekdays must be a list of day names, for example [\"Monday\", \"Thursday\"].")
    names = {name.lower(): number for number, name in enumerate(WEEKDAY_NAMES)}
    wanted = set()
    for day in weekdays:
        number = names.get(str(day).strip().lower())
        if number is None:
            return error_result("invalid_argument", f"'{day}' is not a day name. Use names such as Monday or Thursday.")
        wanted.add(number)
    if not isinstance(count, int) or not 1 <= count <= MAX_SERIES_VISITS:
        return error_result("invalid_argument", f"count must be a whole number from 1 to {MAX_SERIES_VISITS}.")
    target = None
    if preferred_time:
        try:
            target = time.fromisoformat(preferred_time)
        except ValueError:
            return error_result("invalid_argument", f"The time '{preferred_time}' is not in the format HH:MM.")

    by_day: dict[Date, list[dict[str, Any]]] = {}
    for slot in STORE.list_open_slots()["slots"]:
        by_day.setdefault(datetime.fromisoformat(slot["start"]).date(), []).append(slot)
    if not by_day:
        return {"ok": True, "visits": [], "complete": False, "note": "The practice has no open slot. Offer to give the staff a message."}
    last = max(by_day)

    def distance(slot: dict[str, Any]) -> float:
        start = datetime.fromisoformat(slot["start"])
        if target is None:
            return start.hour * 60 + start.minute
        return abs((start.hour * 60 + start.minute) - (target.hour * 60 + target.minute))

    visits: list[dict[str, Any]] = []
    days_without_open_slot: list[str] = []
    day = first
    while day <= last and len(visits) < count:
        if day.weekday() in wanted:
            slots = by_day.get(day, [])
            if slots:
                visits.append(min(slots, key=distance))
            else:
                days_without_open_slot.append(day.isoformat())
        day += timedelta(days=1)

    result: dict[str, Any] = {"ok": True, "visits": visits, "complete": len(visits) == count}
    if days_without_open_slot:
        result["days_without_open_slot"] = days_without_open_slot
    if len(visits) < count:
        result["note"] = (
            f"The open slots end on {last.isoformat()}. The series has {len(visits)} of {count} visits. "
            "Offer the caller the visits found, and offer to give the staff a message for the rest."
        )
    return result
