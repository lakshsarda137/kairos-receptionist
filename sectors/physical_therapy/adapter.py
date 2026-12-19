"""The tool adapter module of the physical therapy sector.

The setting SECTOR=physical_therapy in .env makes load_tools() import sectors/physical_therapy/adapter.py.
get_tools() returns the office tools, connected to the physical therapy sample data, and three more tools:
check_referral, find_series_slots and book_visit_series. The book_appointment tool of this sector
checks the referral before the booking. See receptionist/tools/loader.py for the adapter contract.
"""

from __future__ import annotations

import dataclasses

from receptionist.tools import READ, WRITE, Tool
from receptionist.tools.office_store import ERROR_NOTE, TWO_CALLS_NOTE, office_tools, schema
from sectors.physical_therapy import tools
from sectors.physical_therapy.tools import MAX_SERIES_VISITS, STORE

REFERRAL_NOTE = "The tool refuses the booking when the patient has no valid doctor's referral. "
OFFICE_BOOKING_START = "Book a new appointment for a patient in an open slot. "


def get_tools() -> list[Tool]:
    """Return the Tool records of the eleven tools of the physical therapy sector."""
    result = []
    for tool in office_tools(STORE):
        if tool.name == "book_appointment":
            # The same parameters as the office tool. The function checks the referral before the booking.
            tool = dataclasses.replace(
                tool,
                description=(
                    "Book one visit for a patient in an open slot. Call check_referral first. "
                    + REFERRAL_NOTE
                    + tool.description.removeprefix(OFFICE_BOOKING_START)
                ),
                function=tools.book_appointment,
            )
        result.append(tool)
    return result + [
        Tool(
            name="check_referral",
            description=(
                "Return the doctor's referral of a patient: the referring doctor, the reason, the expiry date "
                "and the visits left. Call the tool together with find_patient, before any booking. "
                "When the result has a note, follow the note. " + ERROR_NOTE
            ),
            parameters=schema(
                {"patient_id": {"type": "string", "description": "The patient ID from find_patient."}}, ["patient_id"]
            ),
            access=READ,
            function=tools.check_referral,
            needs_next_step=True,
        ),
        Tool(
            name="find_series_slots",
            description=(
                "Find a series of visits: one open slot on each chosen weekday, week after week, from the first date on. "
                "On each day the tool takes the open slot nearest to the preferred time. "
                "Call the tool when the caller has given the weekdays and the number of visits. " + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "first_date": {"type": "string", "description": "The first day of the series in the format YYYY-MM-DD."},
                    "weekdays": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "The weekday names of the visits, for example [\"Monday\", \"Thursday\"].",
                    },
                    "count": {"type": "integer", "description": f"The number of visits, from 1 to {MAX_SERIES_VISITS}."},
                    "preferred_time": {
                        "type": "string",
                        "description": "Optional. The preferred start time in the format HH:MM, for example 17:00.",
                    },
                },
                ["first_date", "weekdays", "count"],
            ),
            access=READ,
            function=tools.find_series_slots,
            needs_next_step=True,
        ),
        Tool(
            name="book_visit_series",
            description=(
                "Book every visit of a series for a patient in one call. Get the slot IDs from find_series_slots. "
                "The tool books every visit or no visit. " + REFERRAL_NOTE + TWO_CALLS_NOTE + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "patient_id": {"type": "string", "description": "The patient ID from find_patient."},
                    "slot_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "The slot IDs of the visits from find_series_slots.",
                    },
                    "reason": {
                        "type": "string",
                        "description": (
                            "Optional. The reason for the visits in the caller's words from this call. "
                            "Never use the reason of an old appointment."
                        ),
                    },
                },
                ["patient_id", "slot_ids"],
            ),
            access=WRITE,
            function=tools.book_visit_series,
        ),
    ]
