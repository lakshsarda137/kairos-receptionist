"""Tests for the booking workflow files of each sector folder.

Each booking workflow must give the backend model the create_patient tool,
so the receptionist can book the first visit of a new patient.
"""

from pathlib import Path

import pytest

from receptionist.tools.loader import load_tools
from receptionist.workflows import load_workflows

PROJECT = Path(__file__).resolve().parent.parent

# Each item: the workflow folder and the tool adapter module of the folder.
WORKFLOW_FOLDERS = {
    "dental": (PROJECT / "sectors" / "dental" / "workflows", "sectors.dental.adapter"),
    "primary_care": (PROJECT / "sectors" / "primary_care" / "workflows", "sectors.primary_care.adapter"),
}


@pytest.fixture(params=list(WORKFLOW_FOLDERS))
def booking(request):
    folder, adapter = WORKFLOW_FOLDERS[request.param]
    return load_workflows(folder, load_tools(adapter)).select("book_appointment")


def test_the_booking_workflow_has_the_create_patient_tool(booking):
    assert booking.tools.names() == ["find_patient", "create_patient", "list_open_slots", "book_appointment"]
    assert booking.tools.get("create_patient").is_write


def test_the_booking_prompt_explains_the_new_patient_steps(booking):
    prompt = booking.prompt
    assert "create_patient" in prompt
    assert "date of birth" in prompt and "phone number" in prompt
    assert "no tool can create a patient record" not in prompt.lower()


def test_the_booking_prompt_requires_a_yes_before_a_new_patient_record(booking):
    assert "No tool writes an appointment or a patient record before the caller says yes" in booking.prompt


def test_the_booking_prompt_asks_the_caller_for_the_reason(booking):
    assert "Ask the caller for the visit reason" in booking.prompt
    assert "Never use the reason of an old appointment" in booking.prompt
    reason = booking.tools.get("book_appointment").parameters["properties"]["reason"]["description"]
    assert "Never use the reason of an old appointment" in reason
