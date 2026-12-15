"""Tests for receptionist/tools/slots.py: the sample slots start from today.

slots.json holds one list of slot templates for each open day of the office.
The first list is for the first open day on or after today. Each template has a start time
and an end time, with no date. build_slots() gives each template a date.
"""

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from receptionist.tools.slots import SlotDataError, build_slots, has_started

PROJECT = Path(__file__).resolve().parent.parent
DATA_FOLDERS = {
    "placeholder": PROJECT / "placeholder" / "data",
    "dental": PROJECT / "sectors" / "dental" / "data",
    "primary_care": PROJECT / "sectors" / "primary_care" / "data",
}
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# Monday to Friday 08:00 to 17:00. Friday closes at 13:00. Saturday and Sunday are closed.
HOURS = [{"day": day, "open": "08:00", "close": "17:00"} for day in WEEKDAYS[:4]] + [
    {"day": "Friday", "open": "08:00", "close": "13:00"},
    {"day": "Saturday", "open": None, "close": None},
    {"day": "Sunday", "open": None, "close": None},
]

# 2026-12-14 is a Monday.
MONDAY_MORNING = datetime(2026, 12, 14, 7, 0)


def template(slot_id, start, end, provider="Provider A"):
    return {"slot_id": slot_id, "start": start, "end": end, "provider": provider}


def load(folder, file_name):
    with open(folder / file_name, encoding="utf-8") as file:
        return json.load(file)


# ---------------------------------------------------------------- the rules


def test_the_first_list_is_for_today_when_the_office_is_open_today():
    slots = build_slots([[template("slot-1", "09:00", "10:00")]], HOURS, MONDAY_MORNING)
    assert slots == [{"slot_id": "slot-1", "start": "2026-12-14T09:00", "end": "2026-12-14T10:00", "provider": "Provider A"}]


def test_each_later_list_is_for_the_next_open_day():
    days = [[template("slot-1", "09:00", "10:00")], [template("slot-2", "09:00", "10:00")], [template("slot-3", "09:00", "10:00")]]
    slots = build_slots(days, HOURS, MONDAY_MORNING)
    assert [slot["start"] for slot in slots] == ["2026-12-14T09:00", "2026-12-15T09:00", "2026-12-16T09:00"]


def test_closed_days_are_skipped():
    saturday = datetime(2026, 12, 19, 7, 0)
    days = [[template("slot-1", "09:00", "10:00")], [template("slot-2", "09:00", "10:00")]]
    slots = build_slots(days, HOURS, saturday)
    assert [slot["start"] for slot in slots] == ["2026-12-21T09:00", "2026-12-22T09:00"]


def test_a_slot_that_has_started_today_moves_to_the_next_day_that_fits():
    monday_noon = datetime(2026, 12, 14, 12, 0)
    days = [[template("slot-1", "09:00", "10:00"), template("slot-2", "14:00", "15:00")]]
    slots = build_slots(days, HOURS, monday_noon)
    assert {slot["slot_id"]: slot["start"] for slot in slots} == {
        "slot-1": "2026-12-15T09:00",
        "slot-2": "2026-12-14T14:00",
    }


def test_a_slot_outside_the_hours_of_the_day_moves_to_the_next_day_that_fits():
    thursday = datetime(2026, 12, 17, 7, 0)
    # The second open day is Friday. Friday closes at 13:00, so the 14:00 slot moves to Monday.
    days = [[template("slot-1", "09:00", "10:00")], [template("slot-2", "14:00", "15:00")]]
    slots = build_slots(days, HOURS, thursday)
    assert {slot["slot_id"]: slot["start"] for slot in slots} == {
        "slot-1": "2026-12-17T09:00",
        "slot-2": "2026-12-21T14:00",
    }


def test_the_slots_are_in_order_of_start_time():
    thursday = datetime(2026, 12, 17, 7, 0)
    days = [[template("slot-1", "14:00", "15:00")], [template("slot-2", "14:00", "15:00"), template("slot-3", "09:00", "10:00")]]
    slots = build_slots(days, HOURS, thursday)
    starts = [slot["start"] for slot in slots]
    assert starts == sorted(starts)


def test_a_slot_that_fits_no_day_raises_an_error_that_names_the_slot():
    with pytest.raises(SlotDataError, match="slot-9"):
        build_slots([[template("slot-9", "20:00", "21:00")]], HOURS, MONDAY_MORNING)


@pytest.mark.parametrize("bad", [{"slot_id": "slot-1", "start": "9 am", "end": "10:00", "provider": "A"}, {"slot_id": "slot-1"}])
def test_a_template_with_a_missing_or_wrong_field_raises_an_error_that_names_the_slot(bad):
    with pytest.raises(SlotDataError, match="slot-1"):
        build_slots([[bad]], HOURS, MONDAY_MORNING)


def test_has_started_compares_the_slot_start_with_the_time():
    slot = {"slot_id": "slot-1", "start": "2026-12-14T09:00", "end": "2026-12-14T10:00", "provider": "A"}
    assert has_started(slot, datetime(2026, 12, 14, 9, 0)) is True
    assert has_started(slot, datetime(2026, 12, 14, 8, 59)) is False


# ---------------------------------------------------------------- the sample data of each folder


def start_times():
    """Return a start time on each of seven weekdays, in the morning and in the afternoon."""
    first = datetime(2026, 12, 14)
    return [first + timedelta(days=offset, hours=hour) for offset in range(7) for hour in (7, 15)]


@pytest.mark.parametrize("folder", list(DATA_FOLDERS.values()), ids=list(DATA_FOLDERS))
@pytest.mark.parametrize("moment", start_times(), ids=lambda moment: moment.strftime("%a-%H"))
def test_the_sample_slots_start_from_today_and_fit_the_office_hours(folder, moment):
    hours = {row["day"]: row for row in load(folder, "office.json")["hours"]}
    templates = load(folder, "slots.json")
    slots = build_slots(templates, list(hours.values()), moment)

    template_ids = [item["slot_id"] for day in templates for item in day]
    assert sorted(slot["slot_id"] for slot in slots) == sorted(template_ids)
    assert len(set(template_ids)) == len(template_ids)

    first_day = min(datetime.fromisoformat(slot["start"]).date() for slot in slots)
    last_day = max(datetime.fromisoformat(slot["start"]).date() for slot in slots)
    # On a Friday afternoon, the first open day of the dental office is Monday, three days later.
    assert first_day - moment.date() <= timedelta(days=3), "The first slot is more than three days after today."
    assert last_day - moment.date() <= timedelta(days=14)

    for slot in slots:
        start = datetime.fromisoformat(slot["start"])
        end = datetime.fromisoformat(slot["end"])
        assert start > moment, f"{slot['slot_id']} starts before the current time."
        row = hours[WEEKDAYS[start.weekday()]]
        assert row["open"] is not None, f"{slot['slot_id']} is on a day when the office is closed."
        assert row["open"] <= start.strftime("%H:%M") and end.strftime("%H:%M") <= row["close"]
        assert start.date() == end.date() and start < end

    by_provider = {}
    for slot in slots:
        by_provider.setdefault(slot["provider"], []).append(slot)
    for provider_slots in by_provider.values():
        provider_slots.sort(key=lambda slot: slot["start"])
        for earlier, later in zip(provider_slots, provider_slots[1:]):
            assert earlier["end"] <= later["start"], f"{earlier['slot_id']} and {later['slot_id']} overlap."


@pytest.mark.parametrize("folder", list(DATA_FOLDERS.values()), ids=list(DATA_FOLDERS))
def test_every_sample_appointment_names_a_sample_slot(folder):
    template_ids = {item["slot_id"] for day in load(folder, "slots.json") for item in day}
    for appointment in load(folder, "appointments.json"):
        assert appointment["slot_id"] in template_ids


@pytest.mark.parametrize("folder", list(DATA_FOLDERS.values()), ids=list(DATA_FOLDERS))
def test_no_sample_slot_file_contains_a_fixed_date(folder):
    text = (folder / "slots.json").read_text(encoding="utf-8")
    assert re.findall(r"\d{4}-\d{2}-\d{2}", text) == []
