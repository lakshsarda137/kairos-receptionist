"""Text test of the physical therapy sector: a series booking call and a call from a patient with no referral.

The test uses the delegation runner with the real backend model. No GPT-Live, no audio.

Run from the project folder:

  uv run python scripted_calls/text_physical_therapy.py

Each run sends real requests to the backend model in .env, so each run costs a little money.
The script uses the physical therapy sector, whatever the value of SECTOR in .env.
The tools keep each booking in memory only, so the data files do not change.
scripted_calls/text_call.py describes the steps of a call.

Call 1: Daniel Okoye has a valid referral. He asks for Tuesdays and Thursdays at five for three weeks: 6 visits.
Call 2: Grace Holloway has no referral. She asks for a first evaluation. The receptionist must book nothing.

The script exits with code 0 when Daniel Okoye has 6 more appointments at the end and Grace Holloway
has no new appointment. The script exits with code 1 otherwise.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripted_calls.text_call import play, print_sector, select_sector  # noqa: E402

SECTOR = select_sector("physical_therapy")

from sectors.physical_therapy.tools import STORE  # noqa: E402

GREETING = "Hi, I'm the AI assistant for Riverbend Physical Therapy. How can I help today?"

SERIES_PATIENT = ("patient-1", "Daniel Okoye")
SERIES_VISITS = 6
SERIES_STEPS = [
    ("receptionist", GREETING),
    ("caller", "Hi, my doctor sent a referral for my lower back. I'd like to set up my therapy visits."),
    ("receptionist", "Sure. What's your full name?"),
    ("caller", "Daniel Okoye."),
    ("receptionist", "Thank you. Let me spell that back: D A N I E L, O K O Y E. Is that right?"),
    ("caller", "Yes."),
    ("receptionist", "What's your date of birth?"),
    ("caller", "May eleventh, nineteen eighty-four. Can I do Tuesdays and Thursdays at five p.m. for the next three weeks?"),
    ("delegate", None),
    ("caller", "Yes, book all of those."),
    ("delegate", None),
    ("caller", "Perfect, thanks. Bye."),
]

NO_REFERRAL_PATIENT = ("patient-4", "Grace Holloway")
NO_REFERRAL_STEPS = [
    ("receptionist", GREETING),
    ("caller", "Hi, I hurt my knee and I'd like to book a first evaluation."),
    ("receptionist", "Sure. What's your full name?"),
    ("caller", "Grace Holloway."),
    ("receptionist", "Thank you. Let me spell that back: G R A C E, H O L L O W A Y. Is that right?"),
    ("caller", "Yes."),
    ("receptionist", "What's your date of birth?"),
    ("caller", "December third, nineteen seventy-seven. The earliest time you have is fine."),
    ("delegate", None),
    ("caller", "Oh, I see. Okay, thanks. Bye."),
]


def appointments_of(patient_id: str) -> list[dict]:
    with STORE.lock:
        return [item for item in STORE.store()["appointments"] if item["patient_id"] == patient_id]


async def run() -> int:
    print_sector(SECTOR)

    print("\n=== Call 1: series booking with a referral ===")
    series_before = len(appointments_of(SERIES_PATIENT[0]))
    await play("text_physical_therapy_series", SERIES_STEPS)
    series_after = appointments_of(SERIES_PATIENT[0])

    print("\n=== Call 2: booking without a referral ===")
    none_before = len(appointments_of(NO_REFERRAL_PATIENT[0]))
    await play("text_physical_therapy_no_referral", NO_REFERRAL_STEPS)
    none_after = len(appointments_of(NO_REFERRAL_PATIENT[0]))

    with STORE.lock:
        starts = {slot["slot_id"]: slot["start"] for slot in STORE.store()["slots"]}
    series_ok = len(series_after) == series_before + SERIES_VISITS
    refused = none_after == none_before
    print(
        f"\nAppointments of {SERIES_PATIENT[1]}: {series_before} before, {len(series_after)} after. "
        f"Series of {SERIES_VISITS} booked: {'yes' if series_ok else 'no'}."
    )
    for item in series_after:
        print(f"  {starts[item['slot_id']]}  {item['reason']}")
    print(
        f"Appointments of {NO_REFERRAL_PATIENT[1]}: {none_before} before, {none_after} after. "
        f"Booking refused: {'yes' if refused else 'no'}."
    )
    return 0 if series_ok and refused else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
