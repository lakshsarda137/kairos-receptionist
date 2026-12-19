"""Scheduling and office-fact tools that every sector uses, with the data of one sector.

A sector folder (sectors/<name>/) creates one OfficeStore with the path of the sector data folder.
The code in this file is the same for every sector. The office facts, the patients, the slots
and the appointments are in the JSON files of the sector data folder.

The tool functions are methods of a class, so each sector keeps a separate copy of the sample data in memory.

slots.json holds slot times without dates. When a store loads the sample data, build_slots()
in receptionist/tools/slots.py gives each slot a date, so the sample slots start from today.
A slot that has started is not listed and cannot be booked.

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

from receptionist import clock
from receptionist.tools.loader import READ, WRITE, Tool
from receptionist.tools.names import CLOSE, CLOSE_MATCH_NOTE, EXACT, name_match
from receptionist.tools.slots import build_slots, has_started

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

# The error of find_patient for a wrong name, a wrong date of birth and an unknown patient. The text is the same in
# each case and repeats no argument, so a caller cannot find out which detail is wrong.
NO_MATCH_TEXT = (
    "No patient record matches the name and the date of birth together. Ask the caller to spell the first name and "
    "the last name, and to say the date of birth again. Never say which detail is wrong."
)

# The server runs a write in two calls (receptionist/pending_writes.py). The description of each write tool says so,
# because the backend model reads the tool descriptions.
TWO_CALLS_NOTE = (
    "The first call stores the request and returns a confirmation request. Read the details to the caller and ask "
    "for a yes. After the yes, call the tool again with the same arguments. Only the second call writes. "
    "Never tell the caller that the change is done before a result shows the change. "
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


# At least 7 digits, with any other characters between the digits, or the word "refused".
PHONE_PATTERN = r"^(?:(?:\D*\d){7,}\D*|refused)$"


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
        office = self._read_json(OFFICE_FILE)
        patients = self._read_json(PATIENTS_FILE)
        return {
            "office": office,
            "patients": patients,
            "slots": build_slots(self._read_json(SLOTS_FILE), office["hours"], clock.now()),
            "appointments": appointments,
            "summaries": [],
            "requests": {},
            "next_appointment_number": len(appointments) + 1,
            "next_patient_number": len(patients) + 1,
            "next_summary_number": 1,
            "next_request_number": {},
        }

    def store(self) -> dict[str, Any]:
        """Return the in-memory sample data. The caller must hold self.lock. The first call reads the data files."""
        if self._state is None:
            self._state = self._load_state()
        return self._state

    def reset(self) -> None:
        """Reload the sample data from the data files. Delete every saved summary, saved request and created patient."""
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

    @staticmethod
    def _name_match(words: list[str], patient: dict[str, Any]) -> str | None:
        """Return EXACT, CLOSE or None. The words must include a word of the first name and a word of the last name."""
        first = patient["first_name"].lower().split()
        last = patient["last_name"].lower().split()
        if not all(any(name_match([word], part) for word in words) for part in (first, last)):
            return None
        return name_match(words, first + last)

    def _patient_with_appointments(self, state: dict[str, Any], patient: dict[str, Any]) -> dict[str, Any]:
        appointments = []
        for appointment in state["appointments"]:
            if appointment["patient_id"] != patient["patient_id"]:
                continue
            slot = self._find_by_id(state["slots"], "slot_id", appointment["slot_id"])
            listed = {"appointment_id": appointment["appointment_id"]}
            listed.update(self._slot_times(slot))
            listed["reason"] = appointment["reason"]
            appointments.append(listed)
        return {
            "patient_id": patient["patient_id"],
            "name": self._patient_name(patient),
            "date_of_birth": patient["date_of_birth"],
            "phone": patient["phone"],
            "appointments": appointments,
        }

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
        if has_started(slot, clock.now()):
            return None, error_result(
                "slot_started",
                f"The slot '{slot_id}' at {slot['start']} has already started. Call list_open_slots and offer the caller a later slot.",
            )
        return slot, None

    def patient_exists(self, state: dict[str, Any], patient_id: Any) -> bool:
        """Return True when a patient has the ID. The caller must hold self.lock."""
        return self._find_by_id(state["patients"], "patient_id", patient_id) is not None

    @staticmethod
    def unknown_patient_id(patient_id: Any) -> dict[str, Any]:
        return error_result(
            "unknown_patient",
            f"No patient has the ID '{patient_id}'. Call find_patient with the full name and the date of birth to get the patient ID.",
        )

    @staticmethod
    def _unknown_appointment(appointment_id: Any) -> dict[str, Any]:
        return error_result(
            "unknown_appointment",
            f"No appointment has the ID '{appointment_id}'. "
            "Call find_patient with the full name and the date of birth to list the appointments of the patient.",
        )

    # Tool functions.

    def find_patient(self, name: str, date_of_birth: str) -> dict[str, Any]:
        """Return the patient with the name and the exact date of birth. Letter case of the name does not matter.

        The name must have a word of the first name and a word of the last name. When no name matches exactly,
        one record with one changed letter in a word also matches (receptionist/tools/names.py).
        The result then has a "note" for the backend model.

        A wrong name and a wrong date of birth give the same error, so the error does not say whether a patient exists.
        """
        query = clean_text(name)
        if query is None:
            return error_result("invalid_argument", "The patient name is empty. Ask the caller for the full name.")
        try:
            birth = Date.fromisoformat(date_of_birth).isoformat()
        except (TypeError, ValueError):
            return error_result(
                "invalid_date",
                "The date of birth is not in the format YYYY-MM-DD. Ask the caller for the date of birth when the caller has not given the date.",
            )
        words = query.lower().split()
        with self.lock:
            state = self.store()
            matches: dict[str, list[dict[str, Any]]] = {EXACT: [], CLOSE: []}
            for patient in state["patients"]:
                kind = self._name_match(words, patient)
                if kind is not None and patient["date_of_birth"] == birth:
                    matches[kind].append(self._patient_with_appointments(state, patient))
        if matches[EXACT]:
            return {"ok": True, "patients": copy.deepcopy(matches[EXACT])}
        # With two close records, the code cannot tell which patient the caller is.
        if len(matches[CLOSE]) == 1:
            return {"ok": True, "note": CLOSE_MATCH_NOTE, "patients": copy.deepcopy(matches[CLOSE])}
        return error_result("unknown_patient", NO_MATCH_TEXT)

    def list_open_slots(self, date: str | None = None) -> dict[str, Any]:
        """Return every slot that has no appointment and has not started. A date in ISO format limits the result to slots on the date."""
        day_prefix = None
        if date is not None:
            try:
                day_prefix = Date.fromisoformat(date).isoformat()
            except (TypeError, ValueError):
                return error_result(
                    "invalid_date",
                    f"The date '{date}' is not in the format YYYY-MM-DD. Send the date as year, month and day.",
                )
        moment = clock.now()
        with self.lock:
            state = self.store()
            taken = self._taken_slot_ids(state)
            slots = [
                copy.deepcopy(slot)
                for slot in state["slots"]
                if slot["slot_id"] not in taken
                and not has_started(slot, moment)
                and (day_prefix is None or slot["start"].startswith(day_prefix))
            ]
        return {"ok": True, "date": day_prefix, "slots": slots}

    def create_patient(self, first_name: str, last_name: str, date_of_birth: str, phone: str) -> dict[str, Any]:
        """Add a new patient record in memory and return the record.

        The tool rejects a patient with the same first name, last name and date of birth as an existing patient.
        """
        first = clean_text(first_name)
        last = clean_text(last_name)
        phone_text = clean_text(phone)
        if first is None or last is None:
            return error_result("invalid_argument", "The first name or the last name is empty. Ask the caller to spell the full name.")
        if phone_text is None:
            return error_result("invalid_argument", "The phone number is empty. Ask the caller for a phone number.")
        try:
            birth = Date.fromisoformat(date_of_birth)
        except (TypeError, ValueError):
            return error_result(
                "invalid_date",
                f"The date of birth '{date_of_birth}' is not in the format YYYY-MM-DD. Send the date as year, month and day.",
            )
        if birth > clock.now().date():
            return error_result("invalid_date", "The date of birth is after today. Ask the caller for the date of birth again.")
        with self.lock:
            state = self.store()
            for patient in state["patients"]:
                if (
                    patient["first_name"].lower() == first.lower()
                    and patient["last_name"].lower() == last.lower()
                    and patient["date_of_birth"] == birth.isoformat()
                ):
                    return error_result(
                        "patient_exists",
                        "A patient record with this name and date of birth exists. "
                        "Call find_patient with the same name and date of birth to get the patient ID.",
                    )
            existing_ids = {patient["patient_id"] for patient in state["patients"]}
            number = state["next_patient_number"]
            while f"patient-{number}" in existing_ids:
                number += 1
            state["next_patient_number"] = number + 1
            record = {
                "patient_id": f"patient-{number}",
                "first_name": first,
                "last_name": last,
                "date_of_birth": birth.isoformat(),
                "phone": phone_text,
            }
            state["patients"].append(record)
            created = {
                "patient_id": record["patient_id"],
                "name": self._patient_name(record),
                "date_of_birth": record["date_of_birth"],
                "phone": record["phone"],
            }
        return {"ok": True, "patient": created}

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

    def book_appointments(self, patient_id: str, slot_ids: list[str], reason: str | None = None) -> dict[str, Any]:
        """Book several open slots for one patient and return the new appointments, in order of start time.

        The function books every slot or no slot. When one slot is not open, the function books nothing
        and returns the error of that slot. A sector tool calls book_appointments() after the sector checks.
        """
        if not isinstance(slot_ids, list) or not slot_ids or not all(isinstance(slot_id, str) for slot_id in slot_ids):
            return error_result("invalid_argument", "slot_ids must be a list of slot IDs from the tool results.")
        if len(set(slot_ids)) != len(slot_ids):
            return error_result("invalid_argument", "slot_ids names one slot twice. Give each slot ID once.")
        with self.lock:
            state = self.store()
            if not self.patient_exists(state, patient_id):
                return self.unknown_patient_id(patient_id)
            slots = []
            for slot_id in slot_ids:
                slot, error = self._check_open_slot(state, slot_id)
                if error:
                    error["error"] = "No visit was booked. " + error["error"]
                    return error
                slots.append(slot)
            existing_ids = {appointment["appointment_id"] for appointment in state["appointments"]}
            number = state["next_appointment_number"]
            booked = []
            for slot in sorted(slots, key=lambda item: item["start"]):
                while f"appointment-{number}" in existing_ids:
                    number += 1
                appointment = {
                    "appointment_id": f"appointment-{number}",
                    "patient_id": patient_id,
                    "slot_id": slot["slot_id"],
                    "reason": clean_text(reason),
                }
                existing_ids.add(appointment["appointment_id"])
                state["appointments"].append(appointment)
                booked.append(appointment)
            state["next_appointment_number"] = number + 1
            return {"ok": True, "appointments": copy.deepcopy([self._appointment_result(state, item) for item in booked])}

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
        caller_name: str,
        callback_number: str,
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
    """Return the Tool records of the eight office tools, connected to one OfficeStore."""
    return [
        Tool(
            name="find_patient",
            description=(
                "Find a patient record by the full name and the exact date of birth. Use the tool before booking, "
                "rescheduling or cancelling, to get the patient ID and the appointment IDs. Call the tool only when the "
                "caller has said both. Returns the patient with the phone number and the booked appointments. "
                "The server refuses each ID that did not come from a tool result of this call. " + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "name": {
                        "type": "string",
                        "description": "The first name and the last name that the caller gave.",
                    },
                    "date_of_birth": {
                        "type": "string",
                        "description": "The date of birth that the caller said, in the format YYYY-MM-DD. Never guess the date.",
                    },
                },
                ["name", "date_of_birth"],
            ),
            access=READ,
            function=store.find_patient,
            verifies_identity=True,
            needs_next_step=True,
        ),
        Tool(
            name="create_patient",
            description=(
                "Create a patient record for a caller who has no patient record. Call find_patient first. "
                "Call the tool when the caller has given the full name, the date of birth and the phone number. " + TWO_CALLS_NOTE + 
                "Returns the new patient ID for book_appointment. " + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "first_name": {"type": "string", "description": "The first name as the caller spelled the name."},
                    "last_name": {"type": "string", "description": "The last name as the caller spelled the name."},
                    "date_of_birth": {"type": "string", "description": "The date of birth in the format YYYY-MM-DD."},
                    "phone": {"type": "string", "description": "The phone number that the caller gave."},
                },
                ["first_name", "last_name", "date_of_birth", "phone"],
            ),
            access=WRITE,
            function=store.create_patient,
            verifies_identity=True,
            needs_next_step=True,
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
                "and the slot ID from list_open_slots. Call the tool when the caller has chosen the "
                "date and the time. " + TWO_CALLS_NOTE + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "patient_id": {"type": "string", "description": "The patient ID from find_patient."},
                    "slot_id": {"type": "string", "description": "The ID of an open slot from list_open_slots."},
                    "reason": {
                        "type": "string",
                        "description": (
                            "Optional. The reason for the visit in the caller's words from this call. "
                            "Never use the reason of an old appointment."
                        ),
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
                "Call the tool when the caller has chosen the new date and time. " + TWO_CALLS_NOTE + ERROR_NOTE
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
                "Get the appointment ID from find_patient. Call the tool when the caller has named "
                "the appointment to cancel. " + TWO_CALLS_NOTE + ERROR_NOTE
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
                "the caller needs. Call the tool when the caller wants a call back from staff. "
                + TWO_CALLS_NOTE + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "summary": {
                        "type": "string",
                        "description": "A few sentences for staff: what the caller needs and what the receptionist already did.",
                    },
                    "caller_name": {
                        "type": "string",
                        "description": "The name that the caller gave. Never guess the name. Leave the text empty when the caller has not given the name.",
                    },
                    "callback_number": {
                        "type": "string",
                        "pattern": PHONE_PATTERN,
                        "description": (
                            "The phone number that the caller gave for the call back, in digits. Never guess the number. Leave the text empty "
                            "when the caller has not given the number. Write \"refused\" only when the caller does not want to give a number."
                        ),
                    },
                    "patient_id": {
                        "type": "string",
                        "description": "Optional. The patient ID from find_patient, when the caller is a known patient.",
                    },
                },
                ["summary", "caller_name", "callback_number"],
            ),
            access=WRITE,
            function=store.save_staff_summary,
        ),
    ]
