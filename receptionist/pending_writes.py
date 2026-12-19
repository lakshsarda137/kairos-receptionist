"""The stored write of a call and the check of the caller's confirmation before a write.

PRD, Confirmation before a write:
1. The server never runs a write tool at the first request. The server stores the requested write.
2. The receptionist reads the details of the stored write to the caller.
3. The server runs the stored write only when a later delegation requests the same write with the
   same details, and the caller's reply to the reading of the details is a clear agreement.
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
The reading of the details can start only after the server sends the confirmation question: the
result of a delegation whose write call got STORE or WAIT. Receptionist speech between the store and
the question, such as "One moment.", is not the reading. Before the server sends the question, the
delegation runner calls question_sent(). question_sent() saves the reading mark with
mark_transcript(): the number of entries and the length of the last entry. Only the first question
for a stored write saves the mark, so a later question cannot move the mark past a yes.
The reading of the details is receptionist speech after the reading mark: a new receptionist entry,
or new text in a receptionist entry that was the last entry at the mark.
caller_reply_after_reading() returns the last caller entry that starts after the reading.
Text that the caller adds to the caller entry of the request does not count.
A last entry with only courtesy words, such as "Thanks.", does not replace an earlier reply. An "okay" that does not
answer the confirmation question does not replace an earlier reply either.

The caller's agreement
----------------------
The write runs when is_clear_agreement() in receptionist/agreement.py returns True for the reply.
The write also runs after "okay" or "sounds good", but only when the receptionist speech directly before the reply ends with
the confirmation question. Example without a write: the caller asks about parking after the reading, the receptionist
answers, and the caller says "okay".
For any other reply, check() returns WAIT, and the receptionist asks the caller again. The backend model
also gets the instruction to call the write again only after a clear yes. The code check is required:
in the call of 2026-12-15 10:31, the backend model called the write after "When did I say it's a cleaning and an exam".

The PendingWrites record holds at most one stored write. The delegation runner
(receptionist/listeners/delegation.py) keeps one PendingWrites record for each call.
"""

from __future__ import annotations

import dataclasses
import json
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from receptionist.agreement import asks_for_confirmation, is_clear_agreement, is_courtesy, is_okay_reply

# The actions that PendingWrites.check() returns.
STORE = "store"
RUN = "run"
WAIT = "wait"

# The error codes of the results for the backend model.
CONFIRMATION_REQUIRED = "confirmation_required"
CONFIRMATION_STILL_REQUIRED = "confirmation_still_required"
# The caller asked for several changes. The server asks for the yes to this change after the change before.
CHANGE_WAITS_FOR_TURN = "change_waits_for_turn"
# The write has no value or a wrong value for a required detail, so the server does not store the write.
DETAILS_MISSING = "details_missing"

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


@dataclass(frozen=True)
class CallerReply:
    """One caller entry after the reading. after_question is True when the receptionist speech directly before ends with the confirmation question."""

    text: str
    after_question: bool

    @property
    def is_agreement(self) -> bool:
        return is_clear_agreement(self.text) or (self.after_question and is_okay_reply(self.text))

    @property
    def adds_nothing(self) -> bool:
        """True for a "Thanks." or an "Okay." that does not answer the confirmation question."""
        return not self.is_agreement and (is_courtesy(self.text) or is_okay_reply(self.text))


def caller_reply_after_reading(transcript: Sequence[Mapping[str, Any]], mark: TranscriptMark) -> CallerReply | None:
    """Return the last caller entry after the reading of the details, or None when the caller has not replied.

    The function skips later entries with only courtesy words when an earlier reply exists. A caller can
    say "Yes." and then "Thanks." before the backend model requests the write.
    """
    reading = _reading_index(transcript, mark)
    if reading is None:
        return None
    replies: list[CallerReply] = []
    # The receptionist speech since the last caller entry. Speech before the mark is not a part of the reading.
    speech = transcript[reading]["text"][mark.last_entry_length if reading < mark.entry_count else 0 :]
    for entry in transcript[reading + 1 :]:
        if entry["speaker"] == CALLER:
            replies.append(CallerReply(text=entry["text"].strip(), after_question=asks_for_confirmation(speech)))
            speech = ""
        else:
            speech = f"{speech} {entry['text']}"
    if not replies:
        return None
    return next((reply for reply in reversed(replies) if not reply.adds_nothing), replies[-1])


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
    """One stored write: the tool name, the arguments, the delegation of the first request and the transcript marks.

    mark is the transcript mark at the store. reading_mark is the transcript mark when the server sent
    the first confirmation question, or None before the first question.
    """

    tool_name: str
    arguments: dict[str, Any]
    delegation_id: str
    mark: TranscriptMark
    reading_mark: TranscriptMark | None = None


@dataclass(frozen=True)
class WriteCheck:
    """The decision of PendingWrites.check() for one write request.

    action is STORE, RUN or WAIT.
    write is the stored write after the decision. For RUN, write is the write to run now.
    replaced is the earlier stored write that the decision discarded, or None.
    caller_reply is the caller's reply that is not a clear agreement. caller_reply is None for STORE and RUN,
    and for WAIT when the caller has not replied since the reading.
    """

    action: str
    write: PendingWrite
    replaced: PendingWrite | None = None
    caller_reply: str | None = None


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
        RUN: the request matches the stored write, the server sent the confirmation question, and the caller's
        reply after the reading of the details is an agreement (CallerReply.is_agreement).
        The stored write is removed, so a second request cannot run the same write again.
        WAIT: the request matches the stored write, but the caller has not clearly agreed after the reading.
        The stored write and the mark of the stored write stay.

        check() does not wait for anything. Two delegations of one call therefore cannot each get RUN for the same write.
        """
        stored = self.current
        if stored is not None and stored.tool_name == tool_name and same_details(stored.arguments, arguments):
            reply = None
            if stored.reading_mark is not None:
                reply = caller_reply_after_reading(transcript, stored.reading_mark)
            if reply is not None and reply.is_agreement:
                self.current = None
                return WriteCheck(action=RUN, write=stored)
            return WriteCheck(action=WAIT, write=stored, caller_reply=None if reply is None else reply.text)
        new = PendingWrite(
            tool_name=tool_name,
            arguments=dict(arguments),
            delegation_id=delegation_id,
            mark=mark_transcript(transcript),
        )
        self.current = new
        return WriteCheck(action=STORE, write=new, replaced=stored)

    def question_sent(self, write: PendingWrite, transcript: Sequence[Mapping[str, Any]]) -> bool:
        """Save the reading mark of the stored write before the server sends the confirmation question for write.

        write is the stored write that the question is about. The mark is saved only when write is still the
        stored write and the stored write has no reading mark yet. Returns True when question_sent() saved the mark.
        """
        stored = self.current
        if stored is None or stored.reading_mark is not None:
            return False
        if stored.delegation_id != write.delegation_id or stored.tool_name != write.tool_name:
            return False
        if not same_details(stored.arguments, write.arguments):
            return False
        self.current = dataclasses.replace(stored, reading_mark=mark_transcript(transcript))
        return True

    def discard(self) -> PendingWrite | None:
        """Remove the stored write. Return the removed write, or None when no write was stored."""
        stored = self.current
        self.current = None
        return stored


def missing_details(parameters: Mapping[str, Any], arguments: Mapping[str, Any]) -> list[str]:
    """Return each required argument that is absent, is empty or does not match the "pattern" of the JSON Schema."""
    missing = []
    for name in parameters.get("required", []):
        value = arguments.get(name)
        pattern = parameters.get("properties", {}).get(name, {}).get("pattern")
        if value is None or (isinstance(value, str) and (not value.strip() or (pattern and not re.search(pattern, value.strip())))):
            missing.append(name)
    return missing


def details_missing_result(tool_name: str, missing: Sequence[str]) -> dict[str, Any]:
    """Return the tool result for a write without a required detail. The caller must give the detail first."""
    return {
        "ok": False,
        "error_code": DETAILS_MISSING,
        "missing": list(missing),
        "error": f"The server did not store the {tool_name} request. Ask the caller for: {', '.join(missing)}. Then call {tool_name} again.",
    }


def confirmation_request(tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Return the tool result for a stored write. The result asks the backend model to get the caller's yes.

    The workflow files tell the backend model: "When a tool result asks for a confirmation, repeat the
    details and ask for a yes." The result uses the "ok" and "error" fields of the office tool results in receptionist/tools/office_store.py.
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


def next_change_result(tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Return the tool result for a further change that the caller asked for together with another change."""
    return {
        "ok": False,
        "error_code": CHANGE_WAITS_FOR_TURN,
        "stored_write": {"tool": tool_name, "arguments": dict(arguments)},
        "error": (
            f"The server keeps the {tool_name} request and did not run {tool_name}. "
            "The server asks the caller for a yes to this change after the change before is made."
        ),
    }


def waiting_result(tool_name: str, arguments: Mapping[str, Any], caller_reply: str | None = None) -> dict[str, Any]:
    """Return the tool result for a repeated request without a clear agreement of the caller.

    caller_reply is the caller's reply after the reading, or None when the caller has not replied.
    """
    if caller_reply is None:
        problem = "The caller has not answered since the details were read. Ask the caller to say yes to the details."
    else:
        problem = (
            f"The caller's reply \"{caller_reply}\" is not a clear yes. "
            "When the reply is a question, answer the question first. When the caller rejects a detail, ask for the correct detail. "
            "Otherwise read the details again and ask the caller to say yes."
        )
    return {
        "ok": False,
        "error_code": CONFIRMATION_STILL_REQUIRED,
        "caller_reply": caller_reply,
        "stored_write": {"tool": tool_name, "arguments": dict(arguments)},
        "error": f"The server did not run {tool_name}. {problem}",
    }
