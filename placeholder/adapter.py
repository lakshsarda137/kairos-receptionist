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

# The server runs a write in two calls (receptionist/pending_writes.py). The description of each write tool says so,
# because the backend model reads the tool descriptions.
TWO_CALLS_NOTE = (
    "The first call stores the request and returns a confirmation request. Read the details to the caller and ask "
    "for a yes. After the yes, call the tool again with the same arguments. Only the second call writes. "
    "Never tell the caller that the change is done before a result shows the change. "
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
    """Return the Tool records of the eight placeholder tools."""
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
            name="create_patient",
            description=(
                "Create a patient record for a caller who has no patient record. Call find_patient first. "
                "Call the tool when the caller has given the full name, the date of birth and the phone number. " + TWO_CALLS_NOTE + 
                "Returns the new patient ID for book_appointment. " + ERROR_NOTE
            ),
            parameters=_schema(
                {
                    "first_name": {"type": "string", "description": "The first name as the caller spelled the name."},
                    "last_name": {"type": "string", "description": "The last name as the caller spelled the name."},
                    "date_of_birth": {"type": "string", "description": "The date of birth in the format YYYY-MM-DD."},
                    "phone": {"type": "string", "description": "The phone number that the caller gave."},
                },
                ["first_name", "last_name", "date_of_birth", "phone"],
            ),
            access=WRITE,
            function=tools.create_patient,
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
                "and the slot ID from list_open_slots. Call the tool when the caller has chosen the "
                "date and the time. " + TWO_CALLS_NOTE + ERROR_NOTE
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
                "Call the tool when the caller has chosen the new date and time. " + TWO_CALLS_NOTE + ERROR_NOTE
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
                "Get the appointment ID from find_patient. Call the tool when the caller has named "
                "the appointment to cancel. " + TWO_CALLS_NOTE + ERROR_NOTE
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
                "the caller needs. Call the tool when the caller wants a call back from staff. "
                + TWO_CALLS_NOTE + ERROR_NOTE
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
