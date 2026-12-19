"""Tests for receptionist/tools/names.py and the close name matches of both find_patient versions."""

import pytest

from sectors.dental.tools import STORE as dental_store
from receptionist.tools.names import CLOSE, CLOSE_MATCH_NOTE, EXACT, letter_changes, name_match


@pytest.mark.parametrize("first, second, changes", [
    ("gonzales", "gonzalez", 1), ("lindquist", "lindqvist", 1), ("maria", "maria", 0),
    ("okafor", "okafo", 1), ("okafor", "okafooo", 2), ("maria", "mario", 1),
])
def test_letter_changes_counts_changed_added_and_removed_letters(first, second, changes):
    assert letter_changes(first, second) == min(changes, 2)


def test_name_match_prefers_exact_words_and_allows_one_letter_in_long_words():
    assert name_match(["maria", "gonzalez"], ["maria", "gonzalez"]) == EXACT
    assert name_match(["maria", "gonzales"], ["maria", "gonzalez"]) == CLOSE
    # Two changed letters in one word is not close.
    assert name_match(["maria", "gonsales"], ["maria", "gonzalez"]) is None
    # Words of fewer than 4 letters must match exactly.
    assert name_match(["ann"], ["dan"]) is None


def test_dental_find_patient_returns_a_close_match_with_a_note():
    dental_store.reset()
    result = dental_store.find_patient("Maria Gonzales", "1985-04-12")
    assert result["note"] == CLOSE_MATCH_NOTE
    assert [patient["name"] for patient in result["patients"]] == ["Maria Gonzalez"]


def test_dental_find_patient_accepts_no_close_date_of_birth():
    dental_store.reset()
    assert dental_store.find_patient("Maria Gonzales", "1985-04-13")["error_code"] == "unknown_patient"


NEAR_TWINS = [("Hanna", "1999-01-02"), ("Hanno", "1999-01-02")]


def add_near_twins():
    dental_store.reset()
    for first_name, birth in NEAR_TWINS:
        assert dental_store.create_patient(first_name, "Testtwin", birth, "555-0199")["ok"] is True


def test_dental_find_patient_returns_only_the_exact_match_when_one_exists():
    add_near_twins()
    result = dental_store.find_patient("Hanna Testtwin", "1999-01-02")
    dental_store.reset()
    assert "note" not in result
    assert [patient["name"] for patient in result["patients"]] == ["Hanna Testtwin"]


def test_dental_find_patient_returns_no_record_when_two_records_are_close():
    """Two people have the same date of birth, and the name differs by one letter from both names."""
    add_near_twins()
    result = dental_store.find_patient("Hanni Testtwin", "1999-01-02")
    dental_store.reset()
    assert result["error_code"] == "unknown_patient" and "patients" not in result


def test_office_store_find_patient_returns_a_close_match_with_a_note():
    from sectors.dental import tools as dental_tools

    store = dental_tools.STORE
    store.reset()
    first = store.store()["patients"][0]
    # The last letter of the last name is changed to "q": one changed letter.
    result = store.find_patient(f'{first["first_name"]} {first["last_name"][:-1]}q', first["date_of_birth"])
    assert result["note"] == CLOSE_MATCH_NOTE
    assert first["patient_id"] in [patient["patient_id"] for patient in result["patients"]]
