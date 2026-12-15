"""Text for GPT-Live from tool results.

Two kinds of server messages contain tool results:
- The office facts listener (receptionist/listeners/office_facts.py) sends the office facts once,
  with session.thinking.append, at the start of the call.
- The delegation runner (receptionist/listeners/delegation.py) sends the result of a lookup tool
  with session.commentary.append, without a second backend request.

prompts/delegation.md forbids reading out an ID, so readable() removes each ID field.
readable() also writes each date with the weekday name, for example
"2026-12-15T08:30" becomes "Tuesday, December 15, 2026 at 8:30 AM". GPT-Live then needs no
date calculation to say the day.

The OpenAI Delegation guide limits the content of one append to 500 tokens. split_content()
splits a long text into parts of at most MAX_CONTENT_CHARACTERS characters.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Any

from receptionist.clock import MONTH_NAMES, WEEKDAY_NAMES

# English text has about 4 characters per token, so 1500 characters is about 375 tokens.
MAX_CONTENT_CHARACTERS = 1500

DATE_TIME_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?")
DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")

# Fields that carry no information for the caller. "ok" is true in every result that readable() gets.
LEFT_OUT_FIELDS = frozenset({"ok"})


def _is_id_field(name: str) -> bool:
    return name == "id" or name.endswith("_id")


def _day_text(day: date) -> str:
    return f"{WEEKDAY_NAMES[day.weekday()]}, {MONTH_NAMES[day.month - 1]} {day.day}, {day.year}"


def _clock_text(moment: datetime) -> str:
    hour = moment.hour % 12 or 12
    return f"{hour}:{moment.minute:02d} {'AM' if moment.hour < 12 else 'PM'}"


def _text(value: str) -> str:
    """Return a date or a date and time with the weekday name. Return any other text unchanged."""
    try:
        if DATE_TIME_PATTERN.fullmatch(value):
            moment = datetime.fromisoformat(value)
            return f"{_day_text(moment.date())} at {_clock_text(moment)}"
        if DATE_PATTERN.fullmatch(value):
            return _day_text(date.fromisoformat(value))
    except ValueError:
        pass
    return value


def readable(value: Any) -> Any:
    """Return a copy of a tool result without ID fields and "ok", with each date written out."""
    if isinstance(value, dict):
        return {
            key: readable(item)
            for key, item in value.items()
            if not _is_id_field(str(key)) and key not in LEFT_OUT_FIELDS
        }
    if isinstance(value, list):
        return [readable(item) for item in value]
    if isinstance(value, str):
        return _text(value)
    return value


def without_appointment_reasons(value: Any) -> Any:
    """Return a copy of a tool result without the field "reason" of each appointment record.

    An appointment record is a dict with the field "appointment_id". Other reasons stay, such as the reason of a referral.
    """
    if isinstance(value, dict):
        return {
            key: without_appointment_reasons(item)
            for key, item in value.items()
            if not (key == "reason" and "appointment_id" in value)
        }
    if isinstance(value, list):
        return [without_appointment_reasons(item) for item in value]
    return value


def result_text(tool_name: str, output: Any) -> str:
    """Return one line for GPT-Live: "Result of <tool name>: <result as JSON>"."""
    data = output if isinstance(output, str) else json.dumps(readable(output), ensure_ascii=False)
    return f"Result of {tool_name}: {data}"


def split_content(text: str, limit: int | None = None) -> list[str]:
    """Split the text at sentence ends into parts of at most limit characters (MAX_CONTENT_CHARACTERS by default)."""
    if limit is None:
        limit = MAX_CONTENT_CHARACTERS
    pieces = []
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        while len(sentence) > limit:
            cut = sentence.rfind(" ", 0, limit + 1)
            cut = cut if cut > 0 else limit
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            pieces.append(sentence)
    parts: list[str] = []
    for piece in pieces:
        if parts and len(parts[-1]) + 1 + len(piece) <= limit:
            parts[-1] = f"{parts[-1]} {piece}"
        else:
            parts.append(piece)
    return parts
