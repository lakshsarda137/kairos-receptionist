"""Tests for receptionist/tool_text.py: the text of tool results for GPT-Live."""

from receptionist.tool_text import MAX_CONTENT_CHARACTERS, readable, result_text, split_content


def test_readable_removes_id_fields_and_ok_at_every_level():
    result = {
        "ok": True,
        "patient_id": "p-1",
        "slots": [{"slot_id": "slot-4", "id": 7, "provider": "Dr. Omar Haddad"}],
    }
    assert readable(result) == {"slots": [{"provider": "Dr. Omar Haddad"}]}


def test_readable_writes_each_date_with_the_weekday():
    result = {"date": "2026-12-15", "start": "2026-12-15T08:30", "end": "2026-12-15T13:05"}
    assert readable(result) == {
        "date": "Tuesday, December 15, 2026",
        "start": "Tuesday, December 15, 2026 at 8:30 AM",
        "end": "Tuesday, December 15, 2026 at 1:05 PM",
    }


def test_readable_keeps_clock_times_other_text_and_wrong_dates_unchanged():
    result = {"open": "08:00", "address": "214 Maple Street", "date": "2026-13-45", "price_usd": 145, "close": None}
    assert readable(result) == result


def test_result_text_names_the_tool_and_gives_the_data_as_json():
    assert result_text("get_office_info", {"ok": True, "address": "214 Maple Street"}) == (
        'Result of get_office_info: {"address": "214 Maple Street"}'
    )
    assert result_text("lookup", "plain text") == "Result of lookup: plain text"


def test_split_content_keeps_each_part_under_the_limit():
    text = " ".join(f"Sentence number {number} has a few words." for number in range(200))
    parts = split_content(text)
    assert len(parts) > 1
    assert all(len(part) <= MAX_CONTENT_CHARACTERS for part in parts)
    assert " ".join(parts) == text
