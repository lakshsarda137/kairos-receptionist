"""The current time and the date sentence for the backend model.

Every module that needs the current time calls clock.now(). Tests replace clock.now with a
function that returns a fixed time, so the tests give the same result on every day.
A module must call clock.now() through the module, as in "clock.now()". A copy of the
function made with "from receptionist.clock import now" does not change when a test replaces clock.now.

The time is the local time of the computer that runs the server. The time has no time zone.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

# English names, so the result does not depend on the language setting of the computer.
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTH_NAMES = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)


def now() -> datetime:
    """Return the local time of the computer, without a time zone."""
    return datetime.now()


def weekday_name(moment: datetime) -> str:
    """Return the English name of the weekday of the moment, for example "Monday"."""
    return WEEKDAY_NAMES[moment.weekday()]


# The number of days that date_line() lists after today, so no model has to calculate a date.
CALENDAR_DAYS = 14

# The name of today's weekday alone is also unclear: on a Tuesday, "Tuesday" can mean today or the Tuesday 7 days later.
# "Next" with a weekday is unclear when the weekday comes this many days after today, or fewer.
# Example: on a Monday, "next Tuesday" can mean tomorrow or the Tuesday 8 days later.
UNCLEAR_NEXT_DAYS = 3


def _date_words(day: date) -> str:
    return f"{WEEKDAY_NAMES[day.weekday()]}, {MONTH_NAMES[day.month - 1]} {day.day} ({day.isoformat()})"


def date_line(moment: datetime | None = None) -> str:
    """Return the sentences that tell a model the date of today, the next CALENDAR_DAYS days and the unclear dates.

    moment defaults to clock.now(). The backend model client puts the sentences before the prompt
    of every request. The office facts listener sends the same sentences to GPT-Live.
    """
    if moment is None:
        moment = now()
    today = moment.date()
    calendar = "; ".join(_date_words(today + timedelta(days=offset)) for offset in range(1, CALENDAR_DAYS + 1))
    unclear = "; ".join(
        f"next {WEEKDAY_NAMES[(today + timedelta(days=offset)).weekday()]} can mean "
        f"{_date_words(today + timedelta(days=offset))} or {_date_words(today + timedelta(days=offset + 7))}"
        for offset in range(1, UNCLEAR_NEXT_DAYS + 1)
    )
    tomorrow = today + timedelta(days=1)
    week_later = tomorrow + timedelta(days=7)
    example = (
        f"Do you mean tomorrow, {MONTH_NAMES[tomorrow.month - 1]} {tomorrow.day}, or "
        f"{WEEKDAY_NAMES[week_later.weekday()]}, {MONTH_NAMES[week_later.month - 1]} {week_later.day}?"
    )
    weekday = weekday_name(moment)
    next_week = today + timedelta(days=7)
    return (
        f"Today is {weekday}, {moment.day} {MONTH_NAMES[moment.month - 1]} {moment.year}. "
        f"The date in the format YYYY-MM-DD is {today.isoformat()}. "
        f"The next {CALENDAR_DAYS} days are: {calendar}. "
        "Work out each date that the caller names from today's date and this list. "
        f"The word \"{weekday}\" alone is unclear, because the weekday of today is {weekday}. "
        f"\"{weekday}\" can mean today, {MONTH_NAMES[today.month - 1]} {today.day} ({today.isoformat()}), "
        f"or next week, {MONTH_NAMES[next_week.month - 1]} {next_week.day} ({next_week.isoformat()}). "
        "Before you look up a time, ask: \"Do you mean today or next week?\" "
        f"The word \"next\" with a weekday is unclear when the weekday comes 1 to {UNCLEAR_NEXT_DAYS} days after today. "
        f"Today the unclear cases are: {unclear}. "
        "Before you look up an unclear date, ask the caller which of the two dates the caller means. Name both dates. "
        f"Example: \"{example}\""
    )
