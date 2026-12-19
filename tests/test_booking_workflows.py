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


SECTORS = ("dental", "primary_care", "physical_therapy")


def workflows_with_a_patient_search():
    for sector in SECTORS:
        for workflow in load_workflows(PROJECT / "sectors" / sector / "workflows", load_tools(f"sectors.{sector}.adapter")):
            if "find_patient" in workflow.tools:
                yield pytest.param(workflow, id=f"{sector}-{workflow.name}")


@pytest.mark.parametrize("workflow", list(workflows_with_a_patient_search()))
def test_each_prompt_with_a_patient_search_asks_for_the_date_of_birth_and_hides_the_wrong_detail(workflow):
    assert "Call find_patient with the full name and the date of birth" in workflow.prompt
    assert "Never say which detail is wrong" in workflow.prompt
    assert "more than one patient matches" not in workflow.prompt


@pytest.mark.parametrize("sector", SECTORS)
def test_the_sector_prompt_of_gpt_live_asks_for_the_name_and_the_date_of_birth(sector):
    text = (PROJECT / "sectors" / sector / "prompts" / "personality.md").read_text(encoding="utf-8")
    assert "the full name and the date of birth" in text
    assert "Never say which detail is wrong" in text


def test_the_booking_prompt_requires_a_yes_before_a_new_patient_record(booking):
    assert "No tool writes an appointment or a patient record before the caller says yes" in booking.prompt


def test_the_booking_prompt_asks_the_caller_for_the_reason(booking):
    assert "Ask the caller for the visit reason" in booking.prompt
    assert "Never use the reason of an old appointment" in booking.prompt
    reason = booking.tools.get("book_appointment").parameters["properties"]["reason"]["description"]
    assert "Never use the reason of an old appointment" in reason
