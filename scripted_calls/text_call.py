"""Shared code of the text tests of one sector: scripted_calls/text_primary_care.py and text_physical_therapy.py.

A text test plays a call through the delegation runner with the real backend model. No GPT-Live, no audio.

The steps of a call work as in scripted_calls/text_booking.py:
- A "receptionist" step is a line that GPT-Live says without the backend: the greeting, the
  question for the name and the spelling. prompts/delegation.md tells GPT-Live to ask these questions itself.
- A "caller" step is a caller line.
- A "delegate" step sends one session.delegation.created event to the delegation runner, waits for
  the result, and adds the result text to the transcript as the receptionist line.

Call select_sector() before play(). The delegation listener reads the workflows of current_sector()
when play() first imports the listener module.
"""

from __future__ import annotations

import asyncio
import importlib
import itertools
import sys
import tempfile
from pathlib import Path

PROJECT_FOLDER = Path(__file__).resolve().parent.parent
if str(PROJECT_FOLDER) not in sys.path:
    sys.path.insert(0, str(PROJECT_FOLDER))

from receptionist import sector as sector_module  # noqa: E402
from receptionist.sector import Sector  # noqa: E402

LOG_FOLDER = Path(tempfile.mkdtemp(prefix="text-call-"))


def select_sector(name: str) -> Sector:
    """Make current_sector() return the named sector, whatever the value of SECTOR in .env. Return the Sector record."""
    sector = sector_module.load_sector_at_start(name)
    sector_module.current_sector = lambda: sector
    return sector


async def play(session_id: str, steps: list[tuple[str, str | None]]) -> None:
    """Play the steps of one call through the call log, delays, delegation and transcript listeners."""
    from receptionist.sideband import Call
    from scripted_calls.text_booking import TASK_WAIT_SECONDS, TextConnection, print_delegation

    call_log = importlib.import_module("receptionist.listeners.call_log")
    delays = importlib.import_module("receptionist.listeners.delays")
    delegation = importlib.import_module("receptionist.listeners.delegation")
    transcript = importlib.import_module("receptionist.listeners.transcript")
    call_log.LOG_FOLDER = LOG_FOLDER

    call = Call(session_id, [])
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

    for kind, text in steps:
        if kind != "delegate":
            await say(kind, text)
            continue
        delegation_id = f"item_{session_id}_{next(numbers)}"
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
    print(f"Call log: {call_log.log_path(call)}")


def print_sector(sector: Sector) -> None:
    """Print the sector name, the greeting instruction and the tool names of the sector."""
    from receptionist.tools import load_tools

    print(f"Sector: {sector.name}")
    print(f"Greeting instruction: {sector.greeting_file.read_text(encoding='utf-8').strip()}")
    print(f"Tools: {', '.join(load_tools().names())}")
