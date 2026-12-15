"""Tests for receptionist/tools/names.py and the close name matches of both find_patient versions."""

import pytest

from placeholder import tools as placeholder_tools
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


def test_placeholder_find_patient_returns_a_close_match_with_a_note():
    placeholder_tools.reset()
    result = placeholder_tools.find_patient("Maria Gonzales")
    assert result["note"] == CLOSE_MATCH_NOTE
    assert [patient["name"] for patient in result["patients"]] == ["Maria Gonzalez"]


def test_placeholder_find_patient_returns_only_exact_matches_when_one_exists():
    placeholder_tools.reset()
    result = placeholder_tools.find_patient("Okafor")
    assert "note" not in result
    assert sorted(patient["name"] for patient in result["patients"]) == ["Daniel Okafor", "Grace Okafor"]


def test_office_store_find_patient_returns_a_close_match_with_a_note():
    from sectors.dental import tools as dental_tools

    store = dental_tools.STORE
    store.reset()
    first = store.store()["patients"][0]
    # The last letter of the last name is changed to "q": one changed letter.
    result = store.find_patient(f'{first["first_name"]} {first["last_name"][:-1]}q')
    assert result["note"] == CLOSE_MATCH_NOTE
    assert first["patient_id"] in [patient["patient_id"] for patient in result["patients"]]
