"""Transcript listener: stores the transcript of each call from the transcript events.

PRD, Components 2. A delegation event contains only an ID, so the Delegation runner
builds the backend request from the stored transcript. The Delegation runner calls
read_transcript(call) to get the transcript.

GPT-Live sends the caller's speech in session.input_transcript.delta events and the
receptionist's speech in session.output_transcript.delta events. The OpenAI package
describes both events: "Accumulate fragments in delivery order; these events do not
define complete turns or include a transcript-done event." This listener joins
consecutive deltas of one speaker into one entry. A delta of the other speaker starts a
new entry.

GPT-Live can send the closing punctuation of a sentence, such as "?", as a separate delta
after the other speaker has started. A delta with only punctuation and spaces therefore
joins the latest entry of the same speaker and starts no entry.

The entries are stored on the Call object, not in this module. load_listeners() creates
a new module object each time, so the Delegation runner can hold a different module
object. read_transcript() works with any module object, because read_transcript() reads
the entries from the Call object.
"""

import logging
import re

from receptionist.listeners.call_log import write_record

log = logging.getLogger(__name__)

SPEAKERS = {
    "session.input_transcript.delta": "caller",
    "session.output_transcript.delta": "receptionist",
}

# A delta that matches this pattern has only punctuation marks and spaces.
PUNCTUATION_ONLY = re.compile(r"[\s.,!?;:\u2026'\"\u2019\u201d)\-]+")

# The name of the attribute on the Call object that holds the list of entries.
ENTRIES_ATTRIBUTE = "transcript_entries"


def _entries(call) -> list[dict]:
    entries = getattr(call, ENTRIES_ATTRIBUTE, None)
    if entries is None:
        entries = []
        setattr(call, ENTRIES_ATTRIBUTE, entries)
    return entries


def read_transcript(call) -> list[dict]:
    """Return a copy of the transcript of the call, in order.

    Each entry is {"speaker": "caller" or "receptionist", "text": ..., "start_ms": ..., "end_ms": ...}.
    start_ms and end_ms are milliseconds from the start of the session, from the transcript events.
    """
    return [{**entry, "text": entry["text"].strip()} for entry in getattr(call, ENTRIES_ATTRIBUTE, [])]


async def on_call_start(call) -> None:
    _entries(call)


async def on_session_event(call, event: dict) -> None:
    speaker = SPEAKERS.get(event.get("type"))
    if speaker is None:
        return
    delta = event.get("delta") or ""
    if not delta:
        return
    entries = _entries(call)
    if PUNCTUATION_ONLY.fullmatch(delta):
        earlier = next((entry for entry in reversed(entries) if entry["speaker"] == speaker), None)
        if earlier is not None:
            earlier["text"] = earlier["text"].rstrip() + delta.strip()
            return
    if entries and entries[-1]["speaker"] == speaker:
        entry = entries[-1]
        entry["text"] += delta
        if event.get("end_ms") is not None:
            entry["end_ms"] = event["end_ms"]
        return
    entries.append({"speaker": speaker, "text": delta, "start_ms": event.get("start_ms"), "end_ms": event.get("end_ms")})


async def on_call_end(call) -> None:
    # The entries stay on the Call object, so the Delegation runner can still read them.
    write_record(call, "transcript", entries=read_transcript(call))
