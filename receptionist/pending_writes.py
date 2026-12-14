"""The stored write of a call and the check of the caller's confirmation before a write.

PRD, Confirmation before a write:
1. The server never runs a write tool at the first request. The server stores the requested write.
2. The receptionist reads the details of the stored write to the caller.
3. The server runs the stored write only when a later delegation requests the same write with the
   same details. The later delegation must follow caller speech that came after the reading of the details.
4. The server discards the stored write when the details change or the caller changes the request.

The OpenAI Prompting guide (https://developers.openai.com/api/docs/guides/live-prompting) says:
"Your application checks permissions and required confirmations before executing an action."
docs/api_notes.md, item 7 of the contradictions, quotes the guide.

The same write with the same details
------------------------------------
A request is the same write when the tool name is equal and the arguments are equal after
canonical_arguments(). canonical_arguments() ignores the order of the keys, the letter case of text,
extra spaces in text and keys whose value is None. The stored write then runs with the stored
arguments, so the write uses the details that the receptionist read to the caller.

Caller speech after the reading
-------------------------------
The transcript listener (receptionist/listeners/transcript.py) joins consecutive transcript deltas
of one speaker into one entry. A delta of the other speaker starts a new entry.
At the time of the store, mark_transcript() saves the number of entries and the length of the last entry.
The reading of the details is receptionist speech after the mark: a new receptionist entry, or new
text in a receptionist entry that was the last entry at the mark.
caller_spoke_after_reading() returns True when a caller entry starts after the reading.
Text that the caller adds to the caller entry of the request does not count.

The PendingWrites record holds at most one stored write. The delegation runner
(receptionist/listeners/delegation.py) keeps one PendingWrites record for each call.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

# The actions that PendingWrites.check() returns.
STORE = "store"
RUN = "run"
WAIT = "wait"

# The error codes of the results for the backend model.
CONFIRMATION_REQUIRED = "confirmation_required"
CONFIRMATION_STILL_REQUIRED = "confirmation_still_required"

CALLER = "caller"
RECEPTIONIST = "receptionist"


@dataclass(frozen=True)
class TranscriptMark:
    """The size of the transcript at one moment: the number of entries and the length of the last entry text."""

    entry_count: int
    last_entry_length: int


def mark_transcript(transcript: Sequence[Mapping[str, Any]]) -> TranscriptMark:
    """Return the mark of the transcript as the transcript is now."""
    if not transcript:
        return TranscriptMark(entry_count=0, last_entry_length=0)
    return TranscriptMark(entry_count=len(transcript), last_entry_length=len(transcript[-1]["text"]))


def _reading_index(transcript: Sequence[Mapping[str, Any]], mark: TranscriptMark) -> int | None:
    """Return the index of the first receptionist entry with speech after the mark, or None."""
    last = mark.entry_count - 1
    if 0 <= last < len(transcript):
        entry = transcript[last]
        if entry["speaker"] == RECEPTIONIST and len(entry["text"]) > mark.last_entry_length:
            return last
    for index in range(mark.entry_count, len(transcript)):
        if transcript[index]["speaker"] == RECEPTIONIST:
            return index
    return None


def caller_spoke_after_reading(transcript: Sequence[Mapping[str, Any]], mark: TranscriptMark) -> bool:
    """True when a caller entry starts after receptionist speech, and the receptionist speech started after the mark."""
    reading = _reading_index(transcript, mark)
    if reading is None:
        return False
    return any(entry["speaker"] == CALLER for entry in transcript[reading + 1 :])


def _canonical_value(value: Any) -> Any:
    if isinstance(value, str):
        return " ".join(value.split()).casefold()
    if isinstance(value, Mapping):
        return {str(key): _canonical_value(item) for key, item in value.items() if item is not None}
    if isinstance(value, (list, tuple)):
        return [_canonical_value(item) for item in value]
    return value


def canonical_arguments(arguments: Mapping[str, Any]) -> str:
    """Return the arguments as JSON text with sorted keys, lower-case text, single spaces and no None values."""
    return json.dumps(_canonical_value(dict(arguments)), sort_keys=True, default=str)


def same_details(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    """True when the two argument dicts are equal after canonical_arguments()."""
    return canonical_arguments(first) == canonical_arguments(second)


@dataclass(frozen=True)
class PendingWrite:
    """One stored write: the tool name, the arguments, the delegation of the first request and the transcript mark."""

    tool_name: str
    arguments: dict[str, Any]
    delegation_id: str
    mark: TranscriptMark


@dataclass(frozen=True)
class WriteCheck:
    """The decision of PendingWrites.check() for one write request.

    action is STORE, RUN or WAIT.
    write is the stored write after the decision. For RUN, write is the write to run now.
    replaced is the earlier stored write that the decision discarded, or None.
    """

    action: str
    write: PendingWrite
    replaced: PendingWrite | None = None


@dataclass
class PendingWrites:
    """The stored write of one call. current is None when no write waits for the caller's yes."""

    current: PendingWrite | None = field(default=None)

    def check(
        self,
        tool_name: str,
        arguments: Mapping[str, Any],
        delegation_id: str,
        transcript: Sequence[Mapping[str, Any]],
    ) -> WriteCheck:
        """Decide one write request from the backend model.

        STORE: no write was stored, or the stored write has a different tool or different details.
        The request becomes the stored write. A different stored write is discarded and returned in replaced.
        RUN: the request matches the stored write, and the caller spoke after the reading of the details.
        The stored write is removed, so a second request cannot run the same write again.
        WAIT: the request matches the stored write, but the caller has not spoken after the reading.
        The stored write and the mark of the stored write stay.

        check() does not wait for anything. Two delegations of one call therefore cannot each get RUN for the same write.
        """
        stored = self.current
        if stored is not None and stored.tool_name == tool_name and same_details(stored.arguments, arguments):
            if caller_spoke_after_reading(transcript, stored.mark):
                self.current = None
                return WriteCheck(action=RUN, write=stored)
            return WriteCheck(action=WAIT, write=stored)
        new = PendingWrite(
            tool_name=tool_name,
            arguments=dict(arguments),
            delegation_id=delegation_id,
            mark=mark_transcript(transcript),
        )
        self.current = new
        return WriteCheck(action=STORE, write=new, replaced=stored)

    def discard(self) -> PendingWrite | None:
        """Remove the stored write. Return the removed write, or None when no write was stored."""
        stored = self.current
        self.current = None
        return stored


def confirmation_request(tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Return the tool result for a stored write. The result asks the backend model to get the caller's yes.

    The workflow files tell the backend model: "When a tool result asks for a confirmation, repeat the
    details and ask for a yes." The result uses the "ok" and "error" fields of the placeholder tool results.
    """
    return {
        "ok": False,
        "error_code": CONFIRMATION_REQUIRED,
        "stored_write": {"tool": tool_name, "arguments": dict(arguments)},
        "error": (
            f"The server stored the {tool_name} request and did not run {tool_name}. "
            "Repeat the details to the caller and ask the caller to say yes. "
            f"After the caller says yes, call {tool_name} again with the same arguments."
        ),
    }


def waiting_result(tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Return the tool result for a repeated request when the caller has not spoken since the reading."""
    return {
        "ok": False,
        "error_code": CONFIRMATION_STILL_REQUIRED,
        "stored_write": {"tool": tool_name, "arguments": dict(arguments)},
        "error": (
            f"The server did not run {tool_name}. The caller has not answered since the details were read. "
            "Ask the caller to say yes to the details."
        ),
    }
