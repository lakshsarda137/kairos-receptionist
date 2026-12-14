"""Scheduling and office-fact tools that every sector uses, with the data of one sector.

A sector folder (sectors/<name>/) creates one OfficeStore with the path of the sector data folder.
The code in this file is the same for every sector. The office facts, the patients, the slots
and the appointments are in the JSON files of the sector data folder.

The code is the code of placeholder/tools.py, moved into a class. A class lets each sector
keep a separate copy of the sample data in memory.

The write tools change a copy of the sample data in memory.
No tool writes to a file in the data folder. reset() reloads the copy from the files.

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
from typing import Any, Mapping

from receptionist.tools.loader import READ, WRITE, Tool

OFFICE_FILE = "office.json"
PATIENTS_FILE = "patients.json"
SLOTS_FILE = "slots.json"
APPOINTMENTS_FILE = "appointments.json"

# Each office topic lists the fields of office.json that get_office_info() returns for the topic.
DEFAULT_OFFICE_TOPICS = {
    "hours": ("hours",),
    "address": ("office_name", "address", "phone"),
    "prices": ("prices",),
    "insurance": ("accepted_insurance",),
}

ERROR_NOTE = (
    'Each result has "ok". When "ok" is false, the result has an "error" sentence. '
    "Tell the caller the problem in plain words."
)


def error_result(error_code: str, message: str) -> dict[str, Any]:
    """Return an error result with a short code and a sentence for the backend model."""
    return {"ok": False, "error_code": error_code, "error": message}


def clean_text(value: Any) -> str | None:
    """Return the text without spaces at the start and the end. Return None for a value with no text."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def schema(properties: dict, required: list[str]) -> dict:
    """Return a JSON Schema object with the given properties and the given required fields."""
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


class OfficeStore:
    """The in-memory sample data of one sector, and the tool functions that read and change the data."""

    def __init__(self, data_folder: Path, office_topics: Mapping[str, tuple[str, ...]] = DEFAULT_OFFICE_TOPICS) -> None:
        self.data_folder = Path(data_folder)
        self.office_topics = {topic: tuple(fields) for topic, fields in office_topics.items()}
        # The loader runs a plain tool function in a worker thread.
        # The lock stops two tool calls from changing the stored data at the same time.
        self.lock = threading.Lock()
        self._state: dict[str, Any] | None = None

    # Data loading.

    def _read_json(self, file_name: str) -> Any:
        with open(self.data_folder / file_name, encoding="utf-8") as file:
            return json.load(file)

    def _load_state(self) -> dict[str, Any]:
        appointments = self._read_json(APPOINTMENTS_FILE)
        return {
            "office": self._read_json(OFFICE_FILE),
            "patients": self._read_json(PATIENTS_FILE),
            "slots": self._read_json(SLOTS_FILE),
            "appointments": appointments,
            "summaries": [],
            "requests": {},
            "next_appointment_number": len(appointments) + 1,
            "next_summary_number": 1,
            "next_request_number": {},
        }

    def store(self) -> dict[str, Any]:
        """Return the in-memory sample data. The caller must hold self.lock. The first call reads the data files."""
        if self._state is None:
            self._state = self._load_state()
        return self._state

    def reset(self) -> None:
        """Reload the sample data from the data files. Delete every saved staff summary and every saved request."""
        with self.lock:
            self._state = self._load_state()

    def saved_summaries(self) -> list[dict[str, Any]]:
        """Return a copy of the staff summaries saved since the last reset()."""
        with self.lock:
            return copy.deepcopy(self.store()["summaries"])

    def saved_requests(self, kind: str) -> list[dict[str, Any]]:
        """Return a copy of the requests of one kind saved since the last reset(), for example "refill"."""
        with self.lock:
            return copy.deepcopy(self.store()["requests"].get(kind, []))

    # Helpers. Each helper expects the caller to hold self.lock.

    @staticmethod
    def _patient_name(patient: dict[str, Any]) -> str:
        return f"{patient['first_name']} {patient['last_name']}"

    @staticmethod
    def _find_by_id(records: list[dict[str, Any]], field: str, value: Any) -> dict[str, Any] | None:
        for record in records:
            if record[field] == value:
                return record
        return None

    @staticmethod
    def _slot_times(slot: dict[str, Any]) -> dict[str, Any]:
        return {"slot_id": slot["slot_id"], "start": slot["start"], "end": slot["end"], "provider": slot["provider"]}

    @staticmethod
    def _taken_slot_ids(state: dict[str, Any]) -> set[str]:
        return {appointment["slot_id"] for appointment in state["appointments"]}

    def _appointment_result(self, state: dict[str, Any], appointment: dict[str, Any]) -> dict[str, Any]:
        patient = self._find_by_id(state["patients"], "patient_id", appointment["patient_id"])
        slot = self._find_by_id(state["slots"], "slot_id", appointment["slot_id"])
        result = {
            "appointment_id": appointment["appointment_id"],
            "patient_id": appointment["patient_id"],
            "patient_name": self._patient_name(patient) if patient else None,
        }
        result.update(self._slot_times(slot))
        result["reason"] = appointment["reason"]
        return result

    def _check_open_slot(self, state: dict[str, Any], slot_id: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        slot = self._find_by_id(state["slots"], "slot_id", slot_id)
        if slot is None:
            return None, error_result(
                "unknown_slot",
                f"No slot has the ID '{slot_id}'. Call list_open_slots to get the IDs of the open slots.",
            )
        if slot_id in self._taken_slot_ids(state):
            return None, error_result(
                "slot_not_open",
                f"The slot '{slot_id}' at {slot['start']} is not open. Call list_open_slots and offer the caller an open slot.",
            )
        return slot, None

    def patient_exists(self, state: dict[str, Any], patient_id: Any) -> bool:
        """Return True when a patient has the ID. The caller must hold self.lock."""
        return self._find_by_id(state["patients"], "patient_id", patient_id) is not None

    @staticmethod
    def unknown_patient_id(patient_id: Any) -> dict[str, Any]:
        return error_result(
            "unknown_patient",
            f"No patient has the ID '{patient_id}'. Call find_patient with the caller's name to get the patient ID.",
        )

    @staticmethod
    def _unknown_appointment(appointment_id: Any) -> dict[str, Any]:
        return error_result(
            "unknown_appointment",
            f"No appointment has the ID '{appointment_id}'. "
            "Call find_patient with the caller's name to list the appointments of the patient.",
        )

    # Tool functions.

    def find_patient(self, name: str) -> dict[str, Any]:
        """Return every patient whose full name contains each word of the given name. Letter case does not matter."""
        query = clean_text(name)
        if query is None:
            return error_result("invalid_argument", "The patient name is empty. Ask the caller for the full name.")
        words = query.lower().split()
        with self.lock:
            state = self.store()
            matches = []
            for patient in state["patients"]:
                name_words = self._patient_name(patient).lower().split()
                if not all(word in name_words for word in words):
                    continue
                appointments = []
                for appointment in state["appointments"]:
                    if appointment["patient_id"] != patient["patient_id"]:
                        continue
                    slot = self._find_by_id(state["slots"], "slot_id", appointment["slot_id"])
                    listed = {"appointment_id": appointment["appointment_id"]}
                    listed.update(self._slot_times(slot))
                    listed["reason"] = appointment["reason"]
                    appointments.append(listed)
                matches.append(
                    {
                        "patient_id": patient["patient_id"],
                        "name": self._patient_name(patient),
                        "date_of_birth": patient["date_of_birth"],
                        "phone": patient["phone"],
                        "appointments": appointments,
                    }
                )
        if not matches:
            return error_result(
                "unknown_patient",
                f"No patient matches the name '{query}'. Ask the caller to spell the first name and the last name.",
            )
        return {"ok": True, "patients": copy.deepcopy(matches)}

    def list_open_slots(self, date: str | None = None) -> dict[str, Any]:
        """Return every slot without an appointment. A date in ISO format limits the result to slots on the date."""
        day_prefix = None
        if date is not None:
            try:
                day_prefix = Date.fromisoformat(date).isoformat()
            except (TypeError, ValueError):
                return error_result(
                    "invalid_date",
                    f"The date '{date}' is not in the format YYYY-MM-DD. Send the date as year, month and day.",
                )
        with self.lock:
            state = self.store()
            taken = self._taken_slot_ids(state)
            slots = [
                copy.deepcopy(slot)
                for slot in state["slots"]
                if slot["slot_id"] not in taken and (day_prefix is None or slot["start"].startswith(day_prefix))
            ]
        return {"ok": True, "date": day_prefix, "slots": slots}

    def book_appointment(self, patient_id: str, slot_id: str, reason: str | None = None) -> dict[str, Any]:
        """Book an open slot for a patient and return the new appointment."""
        with self.lock:
            state = self.store()
            if not self.patient_exists(state, patient_id):
                return self.unknown_patient_id(patient_id)
            slot, error = self._check_open_slot(state, slot_id)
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
                "reason": clean_text(reason),
            }
            state["appointments"].append(appointment)
            return {"ok": True, "appointment": copy.deepcopy(self._appointment_result(state, appointment))}

    def reschedule_appointment(self, appointment_id: str, new_slot_id: str) -> dict[str, Any]:
        """Move an appointment to an open slot. The previous slot of the appointment becomes open."""
        with self.lock:
            state = self.store()
            appointment = self._find_by_id(state["appointments"], "appointment_id", appointment_id)
            if appointment is None:
                return self._unknown_appointment(appointment_id)
            if appointment["slot_id"] == new_slot_id:
                return error_result(
                    "same_slot",
                    f"The appointment '{appointment_id}' is already in the slot '{new_slot_id}'. Ask the caller for a different time.",
                )
            new_slot, error = self._check_open_slot(state, new_slot_id)
            if error:
                return error
            previous_slot = self._find_by_id(state["slots"], "slot_id", appointment["slot_id"])
            appointment["slot_id"] = new_slot["slot_id"]
            return {
                "ok": True,
                "appointment": copy.deepcopy(self._appointment_result(state, appointment)),
                "previous_slot": copy.deepcopy(self._slot_times(previous_slot)),
            }

    def cancel_appointment(self, appointment_id: str) -> dict[str, Any]:
        """Cancel an appointment and return the cancelled appointment. The slot of the appointment becomes open."""
        with self.lock:
            state = self.store()
            appointment = self._find_by_id(state["appointments"], "appointment_id", appointment_id)
            if appointment is None:
                return self._unknown_appointment(appointment_id)
            cancelled = self._appointment_result(state, appointment)
            state["appointments"].remove(appointment)
            return {"ok": True, "cancelled_appointment": copy.deepcopy(cancelled)}

    def get_office_info(self, topic: str | None = None) -> dict[str, Any]:
        """Return the office facts for a topic from office.json. Without a topic, return every office fact."""
        if topic is None:
            fields = tuple(field for topic_fields in self.office_topics.values() for field in topic_fields)
        elif topic in self.office_topics:
            fields = self.office_topics[topic]
        else:
            return error_result(
                "unknown_topic",
                f"The office topic '{topic}' is not known. The known topics are: {', '.join(self.office_topics)}. "
                "Offer to pass the question to staff with save_staff_summary.",
            )
        with self.lock:
            office = self.store()["office"]
            result: dict[str, Any] = {"ok": True, "topic": topic}
            for field in fields:
                result[field] = copy.deepcopy(office[field])
        return result

    def save_staff_summary(
        self,
        summary: str,
        caller_name: str | None = None,
        callback_number: str | None = None,
        patient_id: str | None = None,
    ) -> dict[str, Any]:
        """Save a written summary of the call for staff in memory and return the ID of the summary."""
        text = clean_text(summary)
        if text is None:
            return error_result("invalid_argument", "The summary is empty. Write what the caller needs before saving the summary.")
        with self.lock:
            state = self.store()
            if patient_id is not None and not self.patient_exists(state, patient_id):
                return self.unknown_patient_id(patient_id)
            summary_id = f"summary-{state['next_summary_number']}"
            state["next_summary_number"] += 1
            saved = {
                "summary_id": summary_id,
                "summary": text,
                "caller_name": clean_text(caller_name),
                "callback_number": clean_text(callback_number),
                "patient_id": patient_id,
            }
            state["summaries"].append(saved)
            return {"ok": True, "summary_id": summary_id, "saved": copy.deepcopy(saved)}

    def save_request(self, kind: str, patient_id: str, fields: Mapping[str, Any]) -> dict[str, Any]:
        """Save one request of a sector-specific kind for a known patient, for example a refill request.

        Returns the request ID. A sector tool calls save_request() after the sector tool checks the fields.
        """
        with self.lock:
            state = self.store()
            if not self.patient_exists(state, patient_id):
                return self.unknown_patient_id(patient_id)
            number = state["next_request_number"].get(kind, 1)
            state["next_request_number"][kind] = number + 1
            request_id = f"{kind}-{number}"
            saved = {"request_id": request_id, "patient_id": patient_id, **copy.deepcopy(dict(fields))}
            state["requests"].setdefault(kind, []).append(saved)
            return {"ok": True, "request_id": request_id, "saved": copy.deepcopy(saved)}


def office_tools(store: OfficeStore) -> list[Tool]:
    """Return the Tool records of the seven office tools, connected to one OfficeStore."""
    return [
        Tool(
            name="find_patient",
            description=(
                "Find a patient record by the caller's name. Use the tool before booking, rescheduling "
                "or cancelling, to get the patient ID and the appointment IDs. Returns each matching patient "
                "with the date of birth, the phone number and the booked appointments. "
                "Confirm the date of birth with the caller when more than one patient matches. " + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "name": {
                        "type": "string",
                        "description": "The name the caller gave: a full name, a first name or a last name.",
                    }
                },
                ["name"],
            ),
            access=READ,
            function=store.find_patient,
        ),
        Tool(
            name="list_open_slots",
            description=(
                "List the open appointment slots. Each slot has a slot ID, a start time, an end time "
                "and a provider. Use the tool before booking or rescheduling. Offer the caller only "
                "slots from the result. " + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "date": {
                        "type": "string",
                        "description": "Optional. A date in the format YYYY-MM-DD. Leave out the date to list every open slot.",
                    }
                },
                [],
            ),
            access=READ,
            function=store.list_open_slots,
        ),
        Tool(
            name="book_appointment",
            description=(
                "Book a new appointment for a patient in an open slot. Get the patient ID from find_patient "
                "and the slot ID from list_open_slots. Call the tool only after the caller confirms the "
                "patient, the date and the time. " + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "patient_id": {"type": "string", "description": "The patient ID from find_patient."},
                    "slot_id": {"type": "string", "description": "The ID of an open slot from list_open_slots."},
                    "reason": {
                        "type": "string",
                        "description": "Optional. The reason for the visit in the caller's words.",
                    },
                },
                ["patient_id", "slot_id"],
            ),
            access=WRITE,
            function=store.book_appointment,
        ),
        Tool(
            name="reschedule_appointment",
            description=(
                "Move an existing appointment to a different open slot. The previous slot becomes open. "
                "Get the appointment ID from find_patient and the new slot ID from list_open_slots. "
                "Call the tool only after the caller confirms the new date and time. " + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "appointment_id": {
                        "type": "string",
                        "description": "The ID of the appointment to move, from find_patient.",
                    },
                    "new_slot_id": {
                        "type": "string",
                        "description": "The ID of the open slot for the appointment, from list_open_slots.",
                    },
                },
                ["appointment_id", "new_slot_id"],
            ),
            access=WRITE,
            function=store.reschedule_appointment,
        ),
        Tool(
            name="cancel_appointment",
            description=(
                "Cancel an existing appointment. The slot of the appointment becomes open. "
                "Get the appointment ID from find_patient. Call the tool only after the caller confirms "
                "the appointment to cancel. " + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "appointment_id": {
                        "type": "string",
                        "description": "The ID of the appointment to cancel, from find_patient.",
                    }
                },
                ["appointment_id"],
            ),
            access=WRITE,
            function=store.cancel_appointment,
        ),
        Tool(
            name="get_office_info",
            description=(
                "Read the office facts: opening hours, address and phone number, prices of services, "
                "or accepted insurance plans. Answer each office question only with facts from the result. "
                "Leave out the topic to get every office fact. " + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "topic": {
                        "type": "string",
                        "enum": list(store.office_topics),
                        "description": "Optional. The kind of office fact to read.",
                    }
                },
                [],
            ),
            access=READ,
            function=store.get_office_info,
        ),
        Tool(
            name="save_staff_summary",
            description=(
                "Save a written summary of the call for the office staff. Use the tool when the caller "
                "needs a person, or when no other tool can complete the request. The summary states what "
                "the caller needs. Call the tool only after the caller agrees to a call back from staff. "
                + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "summary": {
                        "type": "string",
                        "description": "A few sentences for staff: what the caller needs and what the receptionist already did.",
                    },
                    "caller_name": {"type": "string", "description": "Optional. The name of the caller."},
                    "callback_number": {
                        "type": "string",
                        "description": "Optional. The phone number for the call back.",
                    },
                    "patient_id": {
                        "type": "string",
                        "description": "Optional. The patient ID from find_patient, when the caller is a known patient.",
                    },
                },
                ["summary"],
            ),
            access=WRITE,
            function=store.save_staff_summary,
        ),
    ]
