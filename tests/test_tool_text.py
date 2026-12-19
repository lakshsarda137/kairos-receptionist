"""Tests for receptionist/tool_text.py: the text of tool results for GPT-Live."""

from receptionist.tool_text import (
    LATER_DAYS_NOTE, MAX_CONTENT_CHARACTERS, MAX_TIMES_CHARACTERS, compact_times, readable, result_text, split_content, spoken_value,
    without_contact_details,
)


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


def slot(day, hour):
    return {"slot_id": f"slot-{day}-{hour}", "start": f"2026-12-{day}T{hour:02d}:00", "end": f"2026-12-{day}T{hour:02d}:30", "provider": "Dr. Lena Park"}


def test_open_times_have_one_entry_for_each_day():
    assert compact_times({"slots": [slot(15, 9), slot(15, 13), slot(16, 10)]}) == {"slots": {
        "Tuesday, December 15, 2026": "9:00 AM Dr. Lena Park, 1:00 PM Dr. Lena Park", "Wednesday, December 16, 2026": "10:00 AM Dr. Lena Park",
    }}


def test_a_long_list_of_open_times_ends_with_a_note():
    times = compact_times([slot(day, hour) for day in range(14, 31) for hour in range(8, 17)])
    assert times["later days"] == LATER_DAYS_NOTE
    assert len(str(times)) < MAX_TIMES_CHARACTERS + 200


def test_appointments_and_empty_lists_are_not_changed_by_compact_times():
    value = {"slots": [], "appointments": [{"appointment_id": "a", **slot(15, 9)}]}
    assert compact_times(value) == value


def test_without_contact_details_changes_only_patient_records():
    value = {"patients": [{"patient_id": "p", "name": "Ana", "phone": "1", "date_of_birth": "1990-05-17"}], "phone": "2"}
    assert without_contact_details(value) == {"patients": [{"patient_id": "p", "name": "Ana"}], "phone": "2"}


def test_spoken_value_writes_a_record_without_ids():
    assert spoken_value(slot(15, 9)) == "Tuesday, December 15, 2026 at 9:00 AM, Tuesday, December 15, 2026 at 9:30 AM, Dr. Lena Park"


def test_split_content_keeps_each_part_under_the_limit():
    text = " ".join(f"Sentence number {number} has a few words." for number in range(200))
    parts = split_content(text)
    assert len(parts) > 1
    assert all(len(part) <= MAX_CONTENT_CHARACTERS for part in parts)
    assert " ".join(parts) == text
