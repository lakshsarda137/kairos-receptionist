"""The patient IDs and the appointment IDs that were verified in one call.

A caller proves the identity of a patient with the name and the exact date of birth. find_patient checks both.
The delegation runner (receptionist/listeners/delegation.py) keeps one VerifiedIds record for each call.
Before a tool runs, and before a write is stored, the runner refuses each patient ID and each appointment ID
that is not in the record. The check is in code, because the backend model can guess an ID such as "patient-1".

An ID is verified in two cases:
1. The ID is in a successful result of a tool with verifies_identity=True. find_patient and create_patient are such
   tools. create_patient makes a new patient record, so a new patient counts as verified.
2. The ID is an appointment ID, and the same record of a successful result names a verified patient ID.
   For example, book_appointment returns the ID of a new appointment of the verified patient.

The check reads the argument names in ID_FIELDS, at any depth of the arguments.
"""

from __future__ import annotations

from typing import Any, Iterator, Mapping

from receptionist.tools import Tool

PATIENT_ID = "patient_id"
APPOINTMENT_ID = "appointment_id"
ID_FIELDS = (PATIENT_ID, APPOINTMENT_ID)

# The error code of the result for the backend model.
ID_NOT_VERIFIED = "id_not_verified"


def _records(value: Any) -> Iterator[Mapping[str, Any]]:
    """Return each dict inside the value, at any depth."""
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _records(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _records(item)


class VerifiedIds:
    """The verified IDs of one call. A new call starts with no verified ID."""

    def __init__(self) -> None:
        self._ids: set[tuple[str, str]] = set()

    def _has(self, field: str, value: Any) -> bool:
        return isinstance(value, str) and (field, value) in self._ids

    def unverified(self, arguments: Mapping[str, Any]) -> list[str]:
        """Return the name of each ID argument whose value is not verified. An argument with the value None is left out."""
        return [
            field
            for record in _records(arguments)
            for field in ID_FIELDS
            if record.get(field) is not None and not self._has(field, record[field])
        ]

    def add_from_result(self, tool: Tool, output: Any) -> None:
        """Add the IDs that a tool result verifies. A result without "ok": True verifies no ID."""
        if not isinstance(output, Mapping) or output.get("ok") is not True:
            return
        for record in _records(output):
            for field in ID_FIELDS:
                value = record.get(field)
                if not isinstance(value, str):
                    continue
                if tool.verifies_identity or (field == APPOINTMENT_ID and self._has(PATIENT_ID, record.get(PATIENT_ID))):
                    self._ids.add((field, value))


def not_verified_result(tool_name: str, fields: list[str]) -> dict[str, Any]:
    """Return the tool result for a refused call. The result does not say whether a record has the ID."""
    return {
        "ok": False,
        "error_code": ID_NOT_VERIFIED,
        "error": (
            f"The server did not run {tool_name}. The {' and the '.join(dict.fromkeys(fields))} was not verified in this call. "
            "Ask the caller for the full name and the date of birth, and call find_patient with both. "
            "Use only an ID from a tool result of this call. Leave out an optional ID that is not verified."
        ),
    }
