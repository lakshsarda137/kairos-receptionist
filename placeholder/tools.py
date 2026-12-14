"""Placeholder tools for the four assumed workflows of the dental office.

The four assumed workflows are listed in the "Workflows" section of PRD.md:
book an appointment, reschedule or cancel an appointment, answer office questions,
and pass the call to staff with a written summary.

The tools read every office fact from the JSON files in placeholder/data/.
placeholder/tools.py contains no hour, address, price, insurance name, patient name or slot time.

The write tools change a copy of the sample data in memory.
No tool writes to a file in placeholder/data/. reset() reloads the copy from the files.

Every tool returns a dict that the json module can encode.
A successful result has "ok": True. An error result has "ok": False,
an "error_code" for tests and an "error" sentence for the backend model.
"""

from __future__ import annotations

import copy
import json
import threading
from datetime import date as Date
from pathlib import Path
from typing import Any

DATA_FOLDER = Path(__file__).resolve().parent / "data"

OFFICE_FILE = "office.json"
PATIENTS_FILE = "patients.json"
SLOTS_FILE = "slots.json"
APPOINTMENTS_FILE = "appointments.json"

# Each office topic lists the fields of office.json that get_office_info() returns for the topic.
OFFICE_TOPICS = {
    "hours": ("hours",),
    "address": ("office_name", "address", "phone"),
    "prices": ("prices",),
    "insurance": ("accepted_insurance",),
}

# The loader runs a plain tool function in a worker thread.
# The lock stops two tool calls from changing the stored data at the same time.
_lock = threading.Lock()
_state: dict[str, Any] | None = None


def _read_json(file_name: str) -> Any:
    """Read one JSON file from the data folder and return the decoded value."""
    with open(DATA_FOLDER / file_name, encoding="utf-8") as file:
        return json.load(file)


def _load_state() -> dict[str, Any]:
    """Read every data file and return a new in-memory copy of the sample data."""
    appointments = _read_json(APPOINTMENTS_FILE)
    return {
        "office": _read_json(OFFICE_FILE),
        "patients": _read_json(PATIENTS_FILE),
        "slots": _read_json(SLOTS_FILE),
        "appointments": appointments,
        "summaries": [],
        "next_appointment_number": len(appointments) + 1,
        "next_summary_number": 1,
    }


def _store() -> dict[str, Any]:
    """Return the in-memory sample data. The caller must hold _lock.

    The first call reads the data files.
    """
    global _state
    if _state is None:
        _state = _load_state()
    return _state


def reset() -> None:
    """Reload the sample data from the data files and delete every saved staff summary.

    Tests call reset() so each test starts from the sample data.
    """
    global _state
    with _lock:
        _state = _load_state()


def saved_summaries() -> list[dict[str, Any]]:
    """Return a copy of the staff summaries saved since the last reset()."""
    with _lock:
        return copy.deepcopy(_store()["summaries"])


def _error(error_code: str, message: str) -> dict[str, Any]:
    """Return an error result with a short code and a sentence for the backend model."""
    return {"ok": False, "error_code": error_code, "error": message}


def _clean_text(value: Any) -> str | None:
    """Return the text without spaces at the start and the end. Return None for a value with no text."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _patient_name(patient: dict[str, Any]) -> str:
    return f"{patient['first_name']} {patient['last_name']}"


def _find_by_id(records: list[dict[str, Any]], field: str, value: Any) -> dict[str, Any] | None:
    """Return the first record whose field equals the value. Return None when no record matches."""
    for record in records:
        if record[field] == value:
            return record
    return None


def _taken_slot_ids(state: dict[str, Any]) -> set[str]:
    return {appointment["slot_id"] for appointment in state["appointments"]}


def _slot_times(slot: dict[str, Any]) -> dict[str, Any]:
    """Return the slot ID, the start time, the end time and the provider of a slot."""
    return {"slot_id": slot["slot_id"], "start": slot["start"], "end": slot["end"], "provider": slot["provider"]}


def _appointment_result(state: dict[str, Any], appointment: dict[str, Any]) -> dict[str, Any]:
    """Return an appointment with the patient name and the slot times added."""
    patient = _find_by_id(state["patients"], "patient_id", appointment["patient_id"])
    slot = _find_by_id(state["slots"], "slot_id", appointment["slot_id"])
    result = {
        "appointment_id": appointment["appointment_id"],
        "patient_id": appointment["patient_id"],
        "patient_name": _patient_name(patient) if patient else None,
    }
    result.update(_slot_times(slot))
    result["reason"] = appointment["reason"]
    return result


def _check_open_slot(state: dict[str, Any], slot_id: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return the slot and None when the slot is open. Return None and an error result otherwise."""
    slot = _find_by_id(state["slots"], "slot_id", slot_id)
    if slot is None:
        return None, _error(
            "unknown_slot",
            f"No slot has the ID '{slot_id}'. Call list_open_slots to get the IDs of the open slots.",
        )
    if slot_id in _taken_slot_ids(state):
        return None, _error(
            "slot_not_open",
            f"The slot '{slot_id}' at {slot['start']} is not open. Call list_open_slots and offer the caller an open slot.",
        )
    return slot, None


def _unknown_patient_id(patient_id: Any) -> dict[str, Any]:
    return _error(
        "unknown_patient",
        f"No patient has the ID '{patient_id}'. Call find_patient with the caller's name to get the patient ID.",
    )


def _unknown_appointment(appointment_id: Any) -> dict[str, Any]:
    return _error(
        "unknown_appointment",
        f"No appointment has the ID '{appointment_id}'. "
        "Call find_patient with the caller's name to list the appointments of the patient.",
    )


def find_patient(name: str) -> dict[str, Any]:
    """Return every patient whose full name contains each word of the given name.

    Letter case does not matter. Each patient record includes the appointments of the patient.
    """
    query = _clean_text(name)
    if query is None:
        return _error("invalid_argument", "The patient name is empty. Ask the caller for the full name.")
    words = query.lower().split()
    with _lock:
        state = _store()
        matches = []
        for patient in state["patients"]:
            name_words = _patient_name(patient).lower().split()
            if not all(word in name_words for word in words):
                continue
            appointments = []
            for appointment in state["appointments"]:
                if appointment["patient_id"] != patient["patient_id"]:
                    continue
                slot = _find_by_id(state["slots"], "slot_id", appointment["slot_id"])
                listed = {"appointment_id": appointment["appointment_id"]}
                listed.update(_slot_times(slot))
                listed["reason"] = appointment["reason"]
                appointments.append(listed)
            matches.append(
                {
                    "patient_id": patient["patient_id"],
                    "name": _patient_name(patient),
                    "date_of_birth": patient["date_of_birth"],
                    "phone": patient["phone"],
                    "appointments": appointments,
                }
            )
    if not matches:
        return _error(
            "unknown_patient",
            f"No patient matches the name '{query}'. Ask the caller to spell the first name and the last name.",
        )
    return {"ok": True, "patients": copy.deepcopy(matches)}


def list_open_slots(date: str | None = None) -> dict[str, Any]:
    """Return every slot without an appointment. A date in ISO format limits the result to slots on the date."""
    day_prefix = None
    if date is not None:
        try:
            day_prefix = Date.fromisoformat(date).isoformat()
        except (TypeError, ValueError):
            return _error(
                "invalid_date",
                f"The date '{date}' is not in the format YYYY-MM-DD. Send the date as year, month and day.",
            )
    with _lock:
        state = _store()
        taken = _taken_slot_ids(state)
        slots = [
            copy.deepcopy(slot)
            for slot in state["slots"]
            if slot["slot_id"] not in taken and (day_prefix is None or slot["start"].startswith(day_prefix))
        ]
    return {"ok": True, "date": day_prefix, "slots": slots}


def book_appointment(patient_id: str, slot_id: str, reason: str | None = None) -> dict[str, Any]:
    """Book an open slot for a patient and return the new appointment."""
    with _lock:
        state = _store()
        if _find_by_id(state["patients"], "patient_id", patient_id) is None:
            return _unknown_patient_id(patient_id)
        slot, error = _check_open_slot(state, slot_id)
        if error:
            return error
        existing_ids = {appointment["appointment_id"] for appointment in state["appointments"]}
        number = state["next_appointment_number"]
        while f"appointment-{number}" in existing_ids:
            number += 1
        state["next_appointment_number"] = number + 1
        appointment = {
            "appointment_id": f"appointment-{number}",
            "patient_id": patient_id,
            "slot_id": slot["slot_id"],
            "reason": _clean_text(reason),
        }
        state["appointments"].append(appointment)
        return {"ok": True, "appointment": copy.deepcopy(_appointment_result(state, appointment))}


def reschedule_appointment(appointment_id: str, new_slot_id: str) -> dict[str, Any]:
    """Move an appointment to an open slot. The previous slot of the appointment becomes open."""
    with _lock:
        state = _store()
        appointment = _find_by_id(state["appointments"], "appointment_id", appointment_id)
        if appointment is None:
            return _unknown_appointment(appointment_id)
        if appointment["slot_id"] == new_slot_id:
            return _error(
                "same_slot",
                f"The appointment '{appointment_id}' is already in the slot '{new_slot_id}'. Ask the caller for a different time.",
            )
        new_slot, error = _check_open_slot(state, new_slot_id)
        if error:
            return error
        previous_slot = _find_by_id(state["slots"], "slot_id", appointment["slot_id"])
        appointment["slot_id"] = new_slot["slot_id"]
        return {
            "ok": True,
            "appointment": copy.deepcopy(_appointment_result(state, appointment)),
            "previous_slot": copy.deepcopy(_slot_times(previous_slot)),
        }


def cancel_appointment(appointment_id: str) -> dict[str, Any]:
    """Cancel an appointment and return the cancelled appointment. The slot of the appointment becomes open."""
    with _lock:
        state = _store()
        appointment = _find_by_id(state["appointments"], "appointment_id", appointment_id)
        if appointment is None:
            return _unknown_appointment(appointment_id)
        cancelled = _appointment_result(state, appointment)
        state["appointments"].remove(appointment)
        return {"ok": True, "cancelled_appointment": copy.deepcopy(cancelled)}


def get_office_info(topic: str | None = None) -> dict[str, Any]:
    """Return the office facts for a topic from office.json. Without a topic, return every office fact."""
    if topic is None:
        fields = tuple(field for topic_fields in OFFICE_TOPICS.values() for field in topic_fields)
    elif topic in OFFICE_TOPICS:
        fields = OFFICE_TOPICS[topic]
    else:
        return _error(
            "unknown_topic",
            f"The office topic '{topic}' is not known. The known topics are: {', '.join(OFFICE_TOPICS)}. "
            "Offer to pass the question to staff with save_staff_summary.",
        )
    with _lock:
        office = _store()["office"]
        result: dict[str, Any] = {"ok": True, "topic": topic}
        for field in fields:
            result[field] = copy.deepcopy(office[field])
    return result


def save_staff_summary(
    summary: str,
    caller_name: str | None = None,
    callback_number: str | None = None,
    patient_id: str | None = None,
) -> dict[str, Any]:
    """Save a written summary of the call for staff in memory and return the ID of the summary."""
    text = _clean_text(summary)
    if text is None:
        return _error("invalid_argument", "The summary is empty. Write what the caller needs before saving the summary.")
    with _lock:
        state = _store()
        if patient_id is not None and _find_by_id(state["patients"], "patient_id", patient_id) is None:
            return _unknown_patient_id(patient_id)
        summary_id = f"summary-{state['next_summary_number']}"
        state["next_summary_number"] += 1
        saved = {
            "summary_id": summary_id,
            "summary": text,
            "caller_name": _clean_text(caller_name),
            "callback_number": _clean_text(callback_number),
            "patient_id": patient_id,
        }
        state["summaries"].append(saved)
        return {"ok": True, "summary_id": summary_id, "saved": copy.deepcopy(saved)}
