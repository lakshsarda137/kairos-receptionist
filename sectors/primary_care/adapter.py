"""The tool adapter module of the primary care sector.

The setting SECTOR=primary_care in .env makes load_tools() import sectors/primary_care/adapter.py.
get_tools() returns the eight office tools, connected to the primary care sample data,
and the refill tool. See receptionist/tools/loader.py for the adapter contract.
"""

from __future__ import annotations

from receptionist.tools import WRITE, Tool
from receptionist.tools.office_store import ERROR_NOTE, TWO_CALLS_NOTE, office_tools, schema
from sectors.primary_care.tools import STORE, request_prescription_refill


def get_tools() -> list[Tool]:
    """Return the Tool records of the nine tools of the primary care sector."""
    return office_tools(STORE) + [
        Tool(
            name="request_prescription_refill",
            description=(
                "Save a prescription refill request for a clinician to review. The tool does not approve "
                "the refill. Get the patient ID from find_patient. Call the tool when the caller has "
                "named the medicine and the pharmacy. " + TWO_CALLS_NOTE + ERROR_NOTE
            ),
            parameters=schema(
                {
                    "patient_id": {"type": "string", "description": "The patient ID from find_patient."},
                    "medication": {
                        "type": "string",
                        "description": "The name of the medicine in the caller's words, with the strength when the caller gives it.",
                    },
                    "pharmacy": {
                        "type": "string",
                        "description": "The pharmacy name and location that the caller gave.",
                    },
                },
                ["patient_id", "medication", "pharmacy"],
            ),
            access=WRITE,
            function=request_prescription_refill,
        ),
    ]
