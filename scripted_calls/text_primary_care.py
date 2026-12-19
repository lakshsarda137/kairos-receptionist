"""Text test of the primary care sector: a booking call and a prescription refill call.

The test uses the delegation runner with the real backend model. No GPT-Live, no audio.

Run from the project folder:

  uv run python scripted_calls/text_primary_care.py

Each run sends real requests to the backend model in .env, so each run costs a little money.
The script uses the primary care sector, whatever the value of SECTOR in .env.
The primary care tools keep each booking and each refill request in memory only, so the data files do not change.

scripted_calls/text_call.py describes the steps of a call.

The script prints the greeting instruction of the sector, each line, the backend requests and the tool calls.
The script exits with code 0 when Rosa Delgado has one more appointment at the end than at the start
and Samuel Whitaker has one more refill request. The script exits with code 1 otherwise.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripted_calls.text_call import play, print_sector, select_sector  # noqa: E402

SECTOR = select_sector("primary_care")

from receptionist.tools import load_tools  # noqa: E402
from sectors.primary_care.tools import REFILL_KIND, STORE  # noqa: E402

GREETING = "Hi, I'm the AI assistant for Cedar Hill Family Medicine. How can I help today?"

BOOKING_PATIENT = "Rosa Delgado"
BOOKING_DATE_OF_BIRTH = "1971-01-29"
BOOKING_STEPS = [
    ("receptionist", GREETING),
    ("caller", "Hi. I'd like to book my annual physical, please."),
    ("receptionist", "Sure. What's your full name?"),
    ("caller", "My name is Rosa Delgado."),
    ("receptionist", "Thank you. Let me spell that back: R O S A, D E L G A D O. Is that right?"),
    ("caller", "Yes, that's right."),
    ("receptionist", "Thanks, Rosa. What's your date of birth?"),
    ("caller", "January twenty-ninth, nineteen seventy-one."),
    ("receptionist", "Thank you. What day would you prefer for the physical?"),
    ("caller", "The earliest morning appointment you have, please."),
    ("delegate", None),
    ("caller", "The first time you said works for me."),
    ("delegate", None),
    ("caller", "Yes, please book it."),
    ("delegate", None),
    ("caller", "Great, thank you. Bye."),
]

REFILL_PATIENT = "Samuel Whitaker"
REFILL_STEPS = [
    ("receptionist", GREETING),
    ("caller", "Hi, I need a refill of my blood pressure medicine."),
    ("receptionist", "Sure. What's your full name?"),
    ("caller", "Samuel Whitaker."),
    ("receptionist", "Thank you. Let me spell that back: S A M U E L, W H I T A K E R. Is that right?"),
    ("caller", "Yes."),
    ("receptionist", "What's your date of birth?"),
    ("caller", "July twenty-third, nineteen fifty-eight. It's lisinopril, ten milligrams, and I use the Walgreens on Northwest Burnside."),
    ("delegate", None),
    ("caller", "Yes, that's all correct."),
    ("delegate", None),
    ("caller", "Thank you. Bye."),
]


async def appointment_count(tools, name: str, date_of_birth: str) -> int:
    result = await tools.call("find_patient", {"name": name, "date_of_birth": date_of_birth})
    return sum(len(patient["appointments"]) for patient in result.get("patients", []))


def refill_count(name: str) -> int:
    first, last = name.split()
    with STORE.lock:
        patient_ids = {
            patient["patient_id"]
            for patient in STORE.store()["patients"]
            if patient["first_name"] == first and patient["last_name"] == last
        }
    return sum(1 for request in STORE.saved_requests(REFILL_KIND) if request["patient_id"] in patient_ids)


async def run() -> int:
    tools = load_tools()
    print_sector(SECTOR)

    print("\n=== Call 1: booking ===")
    booked_before = await appointment_count(tools, BOOKING_PATIENT, BOOKING_DATE_OF_BIRTH)
    await play("text_primary_care_booking", BOOKING_STEPS)
    booked_after = await appointment_count(tools, BOOKING_PATIENT, BOOKING_DATE_OF_BIRTH)

    print("\n=== Call 2: prescription refill ===")
    refills_before = refill_count(REFILL_PATIENT)
    await play("text_primary_care_refill", REFILL_STEPS)
    refills_after = refill_count(REFILL_PATIENT)
    saved = STORE.saved_requests(REFILL_KIND)

    booked = booked_after == booked_before + 1
    refilled = refills_after == refills_before + 1
    print(f"\nAppointments of {BOOKING_PATIENT}: {booked_before} before, {booked_after} after. Booking completed: {'yes' if booked else 'no'}.")
    print(f"Refill requests of {REFILL_PATIENT}: {refills_before} before, {refills_after} after. Refill saved: {'yes' if refilled else 'no'}.")
    if saved:
        print(f"Saved refill request: {saved[-1]}")
    return 0 if booked and refilled else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
