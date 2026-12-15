"""Tests for the rule that every office fact is in sectors/dental/data/.

An office fact is an hour, an address, a price, an insurance name, a patient name or a slot time.
The tests search the text of sectors/dental/tools.py, sectors/dental/adapter.py and
receptionist/tools/office_store.py for each value in the data files.
"""

import json
import re
from pathlib import Path

import pytest

PROJECT_FOLDER = Path(__file__).resolve().parents[1]
DENTAL_FOLDER = PROJECT_FOLDER / "sectors" / "dental"
DATA_FOLDER = DENTAL_FOLDER / "data"
CODE_FILES = [
    DENTAL_FOLDER / "tools.py",
    DENTAL_FOLDER / "adapter.py",
    PROJECT_FOLDER / "receptionist" / "tools" / "office_store.py",
]


def leaf_values(value):
    """Return every string and every number inside a JSON value. JSON keys are field names, so the keys are skipped."""
    if isinstance(value, dict):
        return [leaf for item in value.values() for leaf in leaf_values(item)]
    if isinstance(value, list):
        return [leaf for item in value for leaf in leaf_values(item)]
    if isinstance(value, bool) or value is None:
        return []
    return [value]


def data_values():
    values = set()
    for path in sorted(DATA_FOLDER.glob("*.json")):
        values.update(leaf_values(json.loads(path.read_text(encoding="utf-8"))))
    return values


def code_text(path):
    return path.read_text(encoding="utf-8")


def test_the_data_folder_has_the_four_sample_data_files():
    names = sorted(path.name for path in DATA_FOLDER.glob("*.json"))
    assert names == ["appointments.json", "office.json", "patients.json", "slots.json"]


def test_the_data_files_hold_every_kind_of_office_fact():
    office = json.loads((DATA_FOLDER / "office.json").read_text(encoding="utf-8"))
    assert office["hours"] and office["address"] and office["prices"] and office["accepted_insurance"]
    patients = json.loads((DATA_FOLDER / "patients.json").read_text(encoding="utf-8"))
    slots = json.loads((DATA_FOLDER / "slots.json").read_text(encoding="utf-8"))
    assert patients and slots


@pytest.mark.parametrize("path", CODE_FILES, ids=lambda path: path.name)
def test_no_data_value_appears_in_the_code_file(path):
    text = code_text(path)
    lower_text = text.lower()
    found = []
    for value in data_values():
        if isinstance(value, str):
            # A string value matches without regard to letter case.
            if value.lower() in lower_text:
                found.append(value)
        else:
            # A number matches only as a whole number, so 95 does not match 1995.
            if re.search(rf"(?<![\d.]){re.escape(str(value))}(?![\d.])", text):
                found.append(value)
    assert found == [], f"{path.name} contains values from the sample data: {found}"


@pytest.mark.parametrize("path", CODE_FILES, ids=lambda path: path.name)
def test_no_clock_time_or_dollar_amount_appears_in_the_code_file(path):
    text = code_text(path)
    assert re.findall(r"\b\d{1,2}:\d{2}\b", text) == []
    assert re.findall(r"\$\s?\d", text) == []
    assert re.findall(r"\b\d{4}-\d{2}-\d{2}\b", text) == []


@pytest.mark.parametrize("path", CODE_FILES, ids=lambda path: path.name)
def test_no_day_name_appears_in_the_code_file(path):
    lower_text = code_text(path).lower()
    for day in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"):
        assert day not in lower_text
