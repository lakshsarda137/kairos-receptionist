"""Tests for sectors/dental/adapter.py.

The tests load the dental tools through receptionist.tools.loader.load_tools(),
the same function that the server calls. Each test reads the expected values from
the JSON files in sectors/dental/data/. No test sends a request over the network.
"""

import json
from datetime import datetime
from pathlib import Path

import pytest

from receptionist import clock
from receptionist.tools import READ, WRITE, Tool, ToolSet
from receptionist.tools.loader import load_tools
from receptionist.tools.slots import build_slots
from sectors.dental import adapter
from sectors.dental.tools import STORE

DATA_FOLDER = Path(__file__).resolve().parents[1] / "sectors" / "dental" / "data"
ADAPTER_MODULE = "sectors.dental.adapter"
# 2026-12-14 is a Monday. The fixture sets the clock to this time before the tools load the sample data.
NOW = datetime(2026, 12, 14, 7, 0)

EXPECTED_ACCESS = {
    "find_patient": READ,
    "list_open_slots": READ,
    "get_office_info": READ,
    "book_appointment": WRITE,
    "reschedule_appointment": WRITE,
    "cancel_appointment": WRITE,
    "save_staff_summary": WRITE,
    "create_patient": WRITE,
}


def load_data(file_name):
    return json.loads((DATA_FOLDER / file_name).read_text(encoding="utf-8"))


def open_slot_ids():
    taken = {appointment["slot_id"] for appointment in load_data("appointments.json")}
    slots = build_slots(load_data("slots.json"), load_data("office.json")["hours"], NOW)
    return [slot["slot_id"] for slot in slots if slot["slot_id"] not in taken]


@pytest.fixture(autouse=True)
def fresh_store(monkeypatch):
    """Set the clock to NOW. Reload the sample data into memory before each test and after each test."""
    monkeypatch.setattr(clock, "now", lambda: NOW)
    STORE.reset()
    yield
    STORE.reset()


def test_get_tools_returns_tool_records():
    records = adapter.get_tools()
    assert all(isinstance(record, Tool) for record in records)
    assert isinstance(ToolSet(records), ToolSet)


def test_loader_loads_the_dental_adapter_with_the_eight_tools_and_labels():
    tool_set = load_tools(ADAPTER_MODULE)
    assert sorted(tool_set.names()) == sorted(EXPECTED_ACCESS)
    for name, access in EXPECTED_ACCESS.items():
        assert tool_set.get(name).access == access
    assert sorted(tool_set.write_names()) == sorted(name for name, access in EXPECTED_ACCESS.items() if access == WRITE)


def test_each_tool_has_a_description_and_an_object_schema_with_known_required_fields():
    for tool in load_tools(ADAPTER_MODULE):
        assert len(tool.description) >= 40
        assert tool.parameters["type"] == "object"
        properties = tool.parameters.get("properties", {})
        for field in tool.parameters.get("required", []):
            assert field in properties
        for field, schema in properties.items():
            assert "type" in schema
            assert schema.get("description")
        assert tool.parameters.get("additionalProperties") is False
        json.dumps(tool.parameters)


async def test_each_tool_is_called_by_name_through_the_tool_set_and_returns_sample_data():
    tool_set = load_tools(ADAPTER_MODULE)
    patients = load_data("patients.json")
    appointments = load_data("appointments.json")
    office = load_data("office.json")
    free = open_slot_ids()
    patient = patients[3]
    patient_name = f"{patient['first_name']} {patient['last_name']}"

    found = await tool_set.call("find_patient", {"name": patient_name, "date_of_birth": patient["date_of_birth"]})
    assert found["patients"][0]["patient_id"] == patient["patient_id"]

    slots = await tool_set.call("list_open_slots", {})
    assert [slot["slot_id"] for slot in slots["slots"]] == free

    info = await tool_set.call("get_office_info", {"topic": "insurance"})
    assert info["accepted_insurance"] == office["accepted_insurance"]

    booked = await tool_set.call(
        "book_appointment", {"patient_id": patient["patient_id"], "slot_id": free[0], "reason": "Checkup"}
    )
    assert booked["ok"] is True and booked["appointment"]["slot_id"] == free[0]

    moved = await tool_set.call(
        "reschedule_appointment", {"appointment_id": appointments[0]["appointment_id"], "new_slot_id": free[1]}
    )
    assert moved["ok"] is True and moved["appointment"]["slot_id"] == free[1]

    cancelled = await tool_set.call("cancel_appointment", {"appointment_id": appointments[1]["appointment_id"]})
    assert cancelled["ok"] is True

    saved = await tool_set.call("save_staff_summary", {"summary": "Caller asks for the office manager.", "caller_name": "Ana Testcaller", "callback_number": "555-0199"})
    assert saved["ok"] is True

    created = await tool_set.call(
        "create_patient",
        {"first_name": "Ana", "last_name": "Testcaller", "date_of_birth": "1990-05-17", "phone": "555-0199"},
    )
    assert created["ok"] is True
    new_patient = await tool_set.call("find_patient", {"name": "Ana Testcaller", "date_of_birth": "1990-05-17"})
    assert new_patient["patients"][0]["patient_id"] == created["patient"]["patient_id"]

    for result in (found, slots, info, booked, moved, cancelled, saved, created):
        assert json.loads(json.dumps(result)) == result


async def test_tool_set_returns_error_results_for_unknown_patient_and_slot_that_is_not_open():
    tool_set = load_tools(ADAPTER_MODULE)
    unknown = await tool_set.call("find_patient", {"name": "Nobody Unknownperson", "date_of_birth": "1985-04-12"})
    assert unknown["ok"] is False and unknown["error_code"] == "unknown_patient"
    taken_slot_id = load_data("appointments.json")[0]["slot_id"]
    patient_id = load_data("patients.json")[3]["patient_id"]
    not_open = await tool_set.call("book_appointment", {"patient_id": patient_id, "slot_id": taken_slot_id})
    assert not_open["ok"] is False and not_open["error_code"] == "slot_not_open"


def test_every_schema_property_matches_a_parameter_of_the_tool_function():
    import inspect

    for tool in load_tools(ADAPTER_MODULE):
        signature = inspect.signature(tool.function)
        properties = tool.parameters.get("properties", {})
        assert set(properties) == set(signature.parameters)
        for field in tool.parameters.get("required", []):
            assert signature.parameters[field].default is inspect.Parameter.empty
