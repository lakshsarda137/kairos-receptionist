"""The tool store and the refill tool of the primary care sector.

STORE holds the primary care sample data from sectors/primary_care/data/ in memory.
The office tool functions are in receptionist/tools/office_store.py. The functions are the same for every sector.
request_prescription_refill() is the one tool that only the primary care sector has.
sectors/primary_care/tools.py contains no office fact. Every office fact is in sectors/primary_care/data/.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from receptionist.tools.office_store import OfficeStore, clean_text, error_result

DATA_FOLDER = Path(__file__).resolve().parent / "data"

STORE = OfficeStore(DATA_FOLDER)

REFILL_KIND = "refill"


def request_prescription_refill(patient_id: str, medication: str, pharmacy: str) -> dict[str, Any]:
    """Save a refill request for a clinician to review. The tool does not approve the refill."""
    medication_text = clean_text(medication)
    if medication_text is None:
        return error_result("invalid_argument", "The medicine name is empty. Ask the caller for the name of the medicine.")
    pharmacy_text = clean_text(pharmacy)
    if pharmacy_text is None:
        return error_result("invalid_argument", "The pharmacy is empty. Ask the caller for the pharmacy name and location.")
    result = STORE.save_request(
        REFILL_KIND,
        patient_id,
        {"medication": medication_text, "pharmacy": pharmacy_text, "status": "waiting_for_clinician_review"},
    )
    if result["ok"]:
        result["note"] = "A clinician reviews the request. The request is not an approval."
    return result
