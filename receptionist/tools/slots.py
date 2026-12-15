"""The function that gives each sample slot a date, so the sample slots start from today.

slots.json holds a list of days. Each day is a list of slot templates.
A slot template has a slot ID, a start time, an end time and a provider, with no date:

    [
      [{"slot_id": "slot-1", "start": "09:00", "end": "10:00", "provider": "..."}],
      [{"slot_id": "slot-2", "start": "10:30", "end": "11:30", "provider": "..."}]
    ]

The first list is for the first day on or after today when the office is open.
The second list is for the next open day, and so on. office.json gives the open days and the hours.

A slot moves to a later day in two cases:
- The slot is outside the office hours of the day, for example 14:00 on a day that closes at 13:00.
- The day is today and the slot starts at or before the current time.
The slot then gets the next day whose office hours contain the slot.

placeholder/tools.py and receptionist/tools/office_store.py call build_slots() when the tools
load the sample data. The data files contain no date, so the sample slots never fall in the past.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, Mapping, Sequence

from receptionist.clock import WEEKDAY_NAMES

# The longest search for a day that fits a slot. A slot that fits no day in this period is a data error.
SEARCH_DAYS = 28

TEMPLATE_FIELDS = ("slot_id", "start", "end", "provider")


class SlotDataError(ValueError):
    """slots.json or the office hours in office.json have a missing or wrong value."""


def _clock_time(value: Any, what: str) -> time:
    """Return the time of a text value in the format HH:MM. Raise SlotDataError for any other value."""
    if not isinstance(value, str) or len(value) != 5:
        raise SlotDataError(f"{what} is '{value}'. A time must have the format HH:MM, for example 09:30.")
    try:
        return time.fromisoformat(value)
    except ValueError:
        raise SlotDataError(f"{what} is '{value}'. A time must have the format HH:MM, for example 09:30.") from None


def _office_hours(hours: Sequence[Mapping[str, Any]]) -> dict[int, tuple[time, time] | None]:
    """Return the opening time and the closing time for each weekday number. None marks a closed day.

    Monday is weekday number 0. A weekday that office.json does not list is a closed day.
    """
    by_weekday: dict[int, tuple[time, time] | None] = {number: None for number in range(7)}
    for row in hours:
        name = row.get("day")
        if name not in WEEKDAY_NAMES:
            raise SlotDataError(f"The office hours name the day '{name}'. The accepted names are: {', '.join(WEEKDAY_NAMES)}.")
        if row.get("open") is None or row.get("close") is None:
            continue
        opening = _clock_time(row["open"], f"The opening time on {name}")
        closing = _clock_time(row["close"], f"The closing time on {name}")
        by_weekday[WEEKDAY_NAMES.index(name)] = (opening, closing)
    return by_weekday


def _check_template(template: Any) -> tuple[str, time, time, str]:
    """Return the slot ID, the start time, the end time and the provider of a slot template."""
    slot_id = template.get("slot_id") if isinstance(template, Mapping) else None
    name = f"The slot '{slot_id}'" if slot_id else "A slot template"
    if not isinstance(template, Mapping) or any(field not in template for field in TEMPLATE_FIELDS):
        raise SlotDataError(f"{name} in slots.json must have the fields: {', '.join(TEMPLATE_FIELDS)}.")
    start = _clock_time(template["start"], f"The start of the slot '{slot_id}'")
    end = _clock_time(template["end"], f"The end of the slot '{slot_id}'")
    if end <= start:
        raise SlotDataError(f"The slot '{slot_id}' ends before the slot starts.")
    return slot_id, start, end, template["provider"]


def _open_days(by_weekday: dict[int, tuple[time, time] | None], first: date, count: int) -> list[date]:
    """Return the first count days on or after the first date when the office is open."""
    days: list[date] = []
    day = first
    while len(days) < count:
        if by_weekday[day.weekday()] is not None:
            days.append(day)
        day += timedelta(days=1)
        if day - first > timedelta(days=SEARCH_DAYS * max(count, 1)):
            raise SlotDataError("The office hours in office.json have no open day.")
    return days


def _fits(by_weekday: dict[int, tuple[time, time] | None], day: date, start: time, end: time, moment: datetime) -> bool:
    """Return True when the office is open on the day, the hours contain the slot and the slot starts after the moment."""
    hours = by_weekday[day.weekday()]
    if hours is None:
        return False
    opening, closing = hours
    return opening <= start and end <= closing and datetime.combine(day, start) > moment


def build_slots(
    days: Sequence[Sequence[Mapping[str, Any]]],
    hours: Sequence[Mapping[str, Any]],
    moment: datetime,
) -> list[dict[str, Any]]:
    """Return the slots of the slot templates with dates from the moment on, in order of start time.

    days is the value of slots.json. hours is the "hours" list of office.json. moment is the current time.
    Each slot has the slot ID, the start and the end in the format YYYY-MM-DDTHH:MM, and the provider.
    Raises SlotDataError with the slot ID when a template has a wrong value or fits no day.
    """
    if not isinstance(days, Sequence) or any(not isinstance(day, Sequence) or isinstance(day, (str, Mapping)) for day in days):
        raise SlotDataError("slots.json must hold a list of days. Each day must be a list of slot templates.")
    by_weekday = _office_hours(hours)
    base_days = _open_days(by_weekday, moment.date(), len(days))

    slots: list[dict[str, Any]] = []
    for base_day, templates in zip(base_days, days):
        for template in templates:
            slot_id, start, end, provider = _check_template(template)
            day = base_day
            while not _fits(by_weekday, day, start, end, moment):
                day += timedelta(days=1)
                if day - base_day > timedelta(days=SEARCH_DAYS):
                    raise SlotDataError(
                        f"The slot '{slot_id}' from {template['start']} to {template['end']} fits the office hours "
                        f"of no day in the {SEARCH_DAYS} days after {base_day.isoformat()}."
                    )
            slots.append(
                {
                    "slot_id": slot_id,
                    "start": datetime.combine(day, start).isoformat(timespec="minutes"),
                    "end": datetime.combine(day, end).isoformat(timespec="minutes"),
                    "provider": provider,
                }
            )
    slots.sort(key=lambda slot: (slot["start"], slot["slot_id"]))
    return slots


def has_started(slot: Mapping[str, Any], moment: datetime) -> bool:
    """Return True when the slot starts at or before the moment."""
    return datetime.fromisoformat(slot["start"]) <= moment
