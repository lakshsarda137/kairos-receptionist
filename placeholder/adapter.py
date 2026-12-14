"""The tool adapter module for the placeholder tools.

The setting TOOL_ADAPTER=placeholder.adapter in .env makes load_tools() import placeholder/adapter.py.
get_tools() returns one Tool record for each placeholder tool in placeholder/tools.py.
Each Tool record has a name, a description for the backend model, a JSON Schema parameter object,
a READ or WRITE label and the tool function. A WRITE tool changes stored data.
See receptionist/tools/loader.py for the adapter contract.

placeholder/adapter.py contains no office fact. Every office fact is in placeholder/data/.
"""

from __future__ import annotations

from placeholder import tools
from receptionist.tools import READ, WRITE, Tool

ERROR_NOTE = (
    'Each result has "ok". When "ok" is false, the result has an "error" sentence. '
    "Tell the caller the problem in plain words."
)


def _schema(properties: dict, required: list[str]) -> dict:
    """Return a JSON Schema object with the given properties and the given required fields."""
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def get_tools() -> list[Tool]:
    """Return the Tool records of the seven placeholder tools."""
    return [
        Tool(
            name="find_patient",
            description=(
                "Find a patient record by the caller's name. Use the tool before booking, rescheduling "
                "or cancelling, to get the patient ID and the appointment IDs. Returns each matching patient "
                "with the date of birth, the phone number and the booked appointments. "
                "Confirm the date of birth with the caller when more than one patient matches. " + ERROR_NOTE
            ),
            parameters=_schema(
                {
                    "name": {
                        "type": "string",
                        "description": "The name the caller gave: a full name, a first name or a last name.",
                    }
                },
                ["name"],
            ),
            access=READ,
            function=tools.find_patient,
        ),
        Tool(
            name="list_open_slots",
            description=(
                "List the open appointment slots. Each slot has a slot ID, a start time, an end time "
                "and a provider. Use the tool before booking or rescheduling. Offer the caller only "
                "slots from the result. " + ERROR_NOTE
            ),
            parameters=_schema(
                {
                    "date": {
                        "type": "string",
                        "description": "Optional. A date in the format YYYY-MM-DD. Leave out the date to list every open slot.",
                    }
                },
                [],
            ),
            access=READ,
            function=tools.list_open_slots,
        ),
        Tool(
            name="book_appointment",
            description=(
                "Book a new appointment for a patient in an open slot. Get the patient ID from find_patient "
                "and the slot ID from list_open_slots. Call the tool only after the caller confirms the "
                "patient, the date and the time. " + ERROR_NOTE
            ),
            parameters=_schema(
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
            function=tools.book_appointment,
        ),
        Tool(
            name="reschedule_appointment",
            description=(
                "Move an existing appointment to a different open slot. The previous slot becomes open. "
                "Get the appointment ID from find_patient and the new slot ID from list_open_slots. "
                "Call the tool only after the caller confirms the new date and time. " + ERROR_NOTE
            ),
            parameters=_schema(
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
            function=tools.reschedule_appointment,
        ),
        Tool(
            name="cancel_appointment",
            description=(
                "Cancel an existing appointment. The slot of the appointment becomes open. "
                "Get the appointment ID from find_patient. Call the tool only after the caller confirms "
                "the appointment to cancel. " + ERROR_NOTE
            ),
            parameters=_schema(
                {
                    "appointment_id": {
                        "type": "string",
                        "description": "The ID of the appointment to cancel, from find_patient.",
                    }
                },
                ["appointment_id"],
            ),
            access=WRITE,
            function=tools.cancel_appointment,
        ),
        Tool(
            name="get_office_info",
            description=(
                "Read the office facts: opening hours, address and phone number, prices of services, "
                "or accepted insurance plans. Answer each office question only with facts from the result. "
                "Leave out the topic to get every office fact. " + ERROR_NOTE
            ),
            parameters=_schema(
                {
                    "topic": {
                        "type": "string",
                        "enum": list(tools.OFFICE_TOPICS),
                        "description": "Optional. The kind of office fact to read.",
                    }
                },
                [],
            ),
            access=READ,
            function=tools.get_office_info,
        ),
        Tool(
            name="save_staff_summary",
            description=(
                "Save a written summary of the call for the office staff. Use the tool when the caller "
                "needs a person, or when no other tool can complete the request. The summary states what "
                "the caller needs. Call the tool only after the caller agrees to a call back from staff. "
                + ERROR_NOTE
            ),
            parameters=_schema(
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
            function=tools.save_staff_summary,
        ),
    ]
