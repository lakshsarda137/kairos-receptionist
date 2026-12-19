"""Text test of the booking: the delegation runner with the real backend model. No GPT-Live, no audio.

Run from the project folder:

  uv run python scripted_calls/text_booking.py

Each run sends real requests to the backend model in .env, so each run costs a little money.
Run as a script, the test uses the dental sector, whatever the value of SECTOR in .env, because
the steps name a dental patient. The dental tools keep each booking in memory only, so the data files do not change.

The script plays the transcript of script 01 (scripted_calls/scripts/01_book_appointment.txt)
turn by turn:
- A "receptionist" step is a line that GPT-Live says without the backend: the greeting, the
  question for the name, the spelling, the question for the date of birth and the question for the day. prompts/delegation.md tells
  GPT-Live to ask these questions itself. The lines are the lines of GPT-Live in a real call.
- A "caller" step is a caller line. "Gonzales" is the spelling that the speech transcript of
  a real call wrote for "Gonzalez".
- A "delegate" step sends one session.delegation.created event to the delegation runner,
  waits for the result, and adds the result text to the transcript as the receptionist line.
  In a real call, GPT-Live speaks the result in GPT-Live's own words.

The script prints each line, the backend requests with the time and the token counts, and the tool calls of each delegation. The
script exits with code 0 when Maria Gonzalez has one more appointment at the end than at the
start, and with code 1 otherwise.
"""

from __future__ import annotations

import asyncio
import importlib
import itertools
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if __name__ == "__main__":
    # The delegation listener reads the workflows of current_sector() at import, so the sector is chosen first.
    # scripted_calls/text_call.py imports this file for the shared code and chooses the sector itself.
    from receptionist import sector as sector_module

    _dental = sector_module.load_sector_at_start("dental")
    sector_module.current_sector = lambda: _dental

from receptionist.sideband import Call  # noqa: E402
from receptionist.tools import load_tools  # noqa: E402

call_log = importlib.import_module("receptionist.listeners.call_log")
delays = importlib.import_module("receptionist.listeners.delays")
delegation = importlib.import_module("receptionist.listeners.delegation")
transcript = importlib.import_module("receptionist.listeners.transcript")

PATIENT = "Maria Gonzalez"
DATE_OF_BIRTH = "1985-04-12"
STEPS = [
    ("receptionist", "Hi, I'm the dental office's AI assistant. How can I help today?"),
    ("caller", "Hi. I'd like to book a teeth cleaning, please."),
    ("receptionist", "Sure. What's your full name?"),
    ("caller", "My name is Maria Gonzales."),
    ("receptionist", "Thank you. Let me spell that back: M A R I A, G O N Z A L E S. Is that right?"),
    ("caller", "Yes, that's right."),
    ("receptionist", "Thanks, Maria. What's your date of birth?"),
    ("caller", "April twelfth, nineteen eighty-five."),
    ("receptionist", "Thank you. What day would you prefer for the cleaning?"),
    ("caller", "The earliest morning appointment you have, please."),
    ("delegate", None),
    ("caller", "The first time you said works for me."),
    ("delegate", None),
    ("caller", "Yes, please book it."),
    ("delegate", None),
    ("caller", "Great, thank you. Bye."),
]
TASK_WAIT_SECONDS = 60


class TextConnection:
    """Replaces the sideband connection. Records each result that the delegation runner sends."""

    def __init__(self) -> None:
        self.results: dict[str, list[str]] = {}
        self.session = SimpleNamespace(
            commentary=SimpleNamespace(append=self._commentary),
            instructions=SimpleNamespace(append=self._ignore),
            thinking=SimpleNamespace(append=self._ignore),
            close=self._close,
        )

    async def _commentary(self, *, content, delegation_id, event_id=None):
        self.results.setdefault(delegation_id, []).append(content)

    async def _ignore(self, **_):
        pass

    async def _close(self, event_id=None):
        pass


async def appointment_count(tools) -> int:
    result = await tools.call("find_patient", {"name": PATIENT, "date_of_birth": DATE_OF_BIRTH})
    return sum(len(patient["appointments"]) for patient in result.get("patients", []))


async def run() -> int:
    tools = load_tools()
    before = await appointment_count(tools)
    log_folder = Path(tempfile.mkdtemp(prefix="text-booking-"))
    call_log.LOG_FOLDER = log_folder
    call = Call("text_booking", [])
    call.sideband = TextConnection()
    for listener in (call_log, delays, delegation, transcript):
        if hasattr(listener, "on_call_start"):
            await listener.on_call_start(call)

    clock_ms = itertools.count(0, 1000)
    numbers = itertools.count(1)

    async def say(speaker: str, text: str) -> None:
        start = next(clock_ms)
        kind = "session.input_transcript.delta" if speaker == "caller" else "session.output_transcript.delta"
        await transcript.on_session_event(call, {"type": kind, "delta": " " + text, "start_ms": start, "end_ms": start + 900})
        print(f"{'Caller' if speaker == 'caller' else 'Receptionist':>12}: {text}", flush=True)

    for kind, text in STEPS:
        if kind != "delegate":
            await say(kind, text)
            continue
        delegation_id = f"item_text_{next(numbers)}"
        event = {"type": "session.delegation.created", "delegation": {"id": delegation_id, "type": "delegation", "target": "client"}}
        for listener in (call_log, delays, delegation):
            await listener.on_session_event(call, event)
        tasks = delegation.running_tasks(call)
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=TASK_WAIT_SECONDS)
        reply = " ".join(call.sideband.results.get(delegation_id, [])) or "(no result)"
        print_delegation(call, delegation_id)
        await say("receptionist", reply)

    for listener in (delegation, call_log):
        await listener.on_call_end(call)
    after = await appointment_count(tools)
    booked = after == before + 1
    print(f"\nAppointments of {PATIENT}: {before} before, {after} after. Booking completed: {'yes' if booked else 'no'}.")
    print(f"Call log of the text test: {call_log.log_path(call)}")
    return 0 if booked else 1


def print_delegation(call, delegation_id: str) -> None:
    """Print the backend requests and the tool calls of one delegation from the call log."""
    path = call_log.log_path(call)
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record.get("delegation_id") != delegation_id:
            continue
        if record["record"] == "delegation_backend":
            print(
                f"{'':>14}[backend {record['step']}, {record['duration_ms']:.0f} ms, "
                f"OpenAI processing {record.get('provider_latency_ms')} ms, "
                f"requests sent {record.get('requests_sent')}, answer from {record.get('answer_from')}, "
                f"tokens in {record.get('input_tokens')}, out {record.get('output_tokens')}, "
                f"reasoning {record.get('reasoning_tokens')}, tool calls: {record['tool_calls']}]"
            )
        elif record["record"] in ("delegation_tool", "delegation_write"):
            details = {key: record[key] for key in ("tool", "action", "is_error") if key in record}
            print(f"{'':>14}[{record['record']}: {details}]")


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
