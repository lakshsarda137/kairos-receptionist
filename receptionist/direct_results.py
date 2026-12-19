"""The text that the server sends to GPT-Live right after the tool calls, with no further backend request.

Before this module, the last backend request of each turn ran no tool. The request only wrote a sentence, and
GPT-Live then said the sentence in GPT-Live's own words. In the calls of 15 December 2026, the request took 3.3 seconds
on average. direct_text() gives GPT-Live the facts of the tool results, and GPT-Live writes the sentence alone.

direct_text() decides from the tool records and the results. The backend model gives no mark, and no rule names a workflow.
direct_text() returns None when the backend model must continue. The cases are:
1. A tool failed, or a result has "ok": False for another reason than the confirmation of the caller or a missing detail.
2. Every result comes from a tool with needs_next_step=True, such as find_patient. Such a result only prepares another tool.
3. Every lookup repeats an earlier lookup of the call. The results have nothing new, so another step must follow.
4. A stored change has an ID that no tool result of the call explains. The server cannot read the detail to the caller.

After a change, the delegation runner adds status_text(): every change of the call and the appointments that the patient has now.

The confirmation check stays in receptionist/pending_writes.py. direct_text() only writes the question.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from receptionist.backend import ToolCall, ToolResult
from receptionist.pending_writes import CHANGE_WAITS_FOR_TURN, CONFIRMATION_REQUIRED, CONFIRMATION_STILL_REQUIRED, DETAILS_MISSING, same_details
from receptionist.tool_text import result_text, spoken_value, without_contact_details
from receptionist.tools import ToolSet

LOOKUP_INTRO = "Office system data for the caller's open questions."
QUESTION_TEXT = (
    "The office system stored the change and has not made the change. Read these details to the caller in one or two short "
    "sentences, and ask the caller to say yes. {details}"
)
UNCLEAR_REPLY_TEXT = (
    "The office system has not made the change, because the caller's reply \"{reply}\" is not a clear yes. When the reply is a question, "
    "answer the question first. When the caller rejects a detail, ask for the correct detail. "
    "Otherwise read the details again, and ask the caller to say yes. {details}"
)
NO_REPLY_TEXT = "The office system has not made the change, because the caller has not said yes. Ask the caller to say yes to the details. {details}"
MISSING_TEXT = (
    "The office system has not stored the change, because details are missing: {missing}. Ask the caller for the {first} in one short "
    "question. Ask for one detail at a time. When the caller has given every detail, delegate again."
)
NEXT_CHANGE_TEXT = (
    "The caller also asked for another change. The other change is not made. The office system asks about the other change after the yes "
    "to the first change. {details}"
)
STATUS_TEXT = (
    "Every change that was made in this call: {changes} Nothing else was booked, moved, cancelled or sent in this call.{appointments} "
    "Never say that another change was made or that another appointment exists."
)
DONE_TEXT = "The change is made. Tell the caller the result in one short sentence."


def _id_field(argument: str) -> str | None:
    """Return the result field that explains an ID argument, or None for an argument that is not an ID.

    "new_slot_id" and "slot_ids" name a slot, so the function returns "slot_id" for both.
    """
    name = argument.removeprefix("new_")
    name = name[:-1] if name.endswith("_ids") else name
    return name if name.endswith("_id") else None


def _records(value: Any):
    """Return each dict inside the value, at any depth."""
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _records(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _records(item)


def _explain(field: str, value: Any, history: Sequence[Mapping[str, Any]]) -> str | None:
    """Return the words for one ID, from the latest tool result with the ID. Return None when no result has the ID.

    The smallest record describes only the item itself: a slot record has fewer fields than an appointment record with the same slot.
    """
    for entry in reversed(history):
        # The result of a stored change repeats the arguments of the change, so only a successful result explains an ID.
        if not isinstance(entry.get("result"), Mapping) or entry["result"].get("ok") is not True:
            continue
        found = [record for record in _records(entry.get("result")) if record.get(field) == value]
        if found:
            record = min(found, key=len)
            plain = {key: item for key, item in record.items() if not isinstance(item, (dict, list)) and key != "end"}
            return spoken_value(without_contact_details(plain)) or None
    return None


def change_details(tool_name: str, arguments: Mapping[str, Any], history: Sequence[Mapping[str, Any]]) -> str | None:
    """Return the change and each detail in words, for example
    "Change: book appointment. Patient: Maria Gonzalez. Slot: Monday, December 21, 2026 at 9:00 AM, Dr. Lena Park. Reason: cleaning."

    Return None when no tool result of the call explains an ID of the arguments.
    """
    parts = [f"Change: {tool_name.replace('_', ' ')}."]
    for argument, value in arguments.items():
        if value is None or value == "":
            continue
        field = _id_field(argument)
        if field is None:
            label, text = argument, spoken_value(value)
        else:
            label = argument.removesuffix("_ids").removesuffix("_id")
            explained = [_explain(field, item, history) for item in (value if isinstance(value, list) else [value])]
            if not explained or None in explained:
                return None
            text = "; ".join(explained)
        parts.append(f"{label.replace('_', ' ').capitalize()}: {text.rstrip('.')}.")
    return " ".join(parts)


def _repeats(tool_call: ToolCall, history: Sequence[Mapping[str, Any]]) -> bool:
    return any(
        entry["tool"] == tool_call.name and isinstance(entry["result"], dict) and entry["result"].get("ok") is True
        and same_details(entry["arguments"], tool_call.arguments)
        for entry in history
    )


def confirmation_text(output: Mapping[str, Any], history: Sequence[Mapping[str, Any]]) -> str | None:
    stored = output["stored_write"]
    details = change_details(stored["tool"], stored["arguments"], history)
    if details is None:
        return None
    if output["error_code"] == CHANGE_WAITS_FOR_TURN:
        return NEXT_CHANGE_TEXT.format(details=details)
    if output["error_code"] == CONFIRMATION_REQUIRED:
        return QUESTION_TEXT.format(details=details)
    reply = output.get("caller_reply")
    return NO_REPLY_TEXT.format(details=details) if reply is None else UNCLEAR_REPLY_TEXT.format(reply=reply, details=details)


def status_text(changes: Sequence[str], lookups: Sequence[Any]) -> str:
    """Return the changes of the call and the appointments that each patient has now.

    changes has one text from change_details() for each change that was made. lookups has the new result of each patient lookup.
    Without the status, GPT-Live told a caller about an appointment that did not exist (call of 2026-12-19 12:44).
    """
    appointments = ""
    for output in lookups:
        for patient in output.get("patients", []) if isinstance(output, Mapping) and output.get("ok") is True else []:
            booked = [
                ", ".join(spoken_value(item[key]) for key in ("start", "provider", "reason") if item.get(key))
                for item in patient.get("appointments", [])
            ]
            appointments += f" All booked appointments of {patient.get('name')} now: {'; '.join(booked) or 'none'}."
    return STATUS_TEXT.format(changes=" ".join(changes), appointments=appointments)


def direct_text(
    tools: ToolSet, tool_calls: Sequence[ToolCall], tool_results: Sequence[ToolResult], earlier: Sequence[Mapping[str, Any]]
) -> str | None:
    """Return the text of the tool results for GPT-Live, or None when the backend model must continue.

    tool_calls and tool_results belong to one backend response, in the same order.
    earlier is the tool history of the call before the response.
    """
    pairs = list(zip(tool_calls, tool_results))
    if not pairs or any(tool_result.is_error or tool_call.name not in tools for tool_call, tool_result in pairs):
        return None
    if all(tools.get(tool_call.name).needs_next_step for tool_call, _ in pairs):
        return _question_of(pairs, earlier)
    lookups_only = not any(tools.get(tool_call.name).is_write for tool_call, _ in pairs)
    if lookups_only and all(_repeats(tool_call, earlier) for tool_call, _ in pairs):
        return None
    history = [*earlier, *({"tool": c.name, "arguments": c.arguments, "result": r.output} for c, r in pairs)]
    texts = []
    for tool_call, tool_result in pairs:
        output = tool_result.output
        if isinstance(output, dict) and output.get("ok") is False:
            if output.get("error_code") == "not_requested":
                continue
            if output.get("error_code") == DETAILS_MISSING:
                names = [name.replace("_", " ") for name in output["missing"]]
                texts.append(MISSING_TEXT.format(missing=", ".join(names), first=names[0]))
                continue
            if output.get("error_code") not in (CONFIRMATION_REQUIRED, CONFIRMATION_STILL_REQUIRED, CHANGE_WAITS_FOR_TURN):
                return None
            text = confirmation_text(output, history)
            if text is None:
                return None
            texts.append(text)
            continue
        text = result_text(tool_call.name, without_contact_details(output))
        texts.append(f"{DONE_TEXT} {text}" if tools.get(tool_call.name).is_write else text)
    return " ".join([LOOKUP_INTRO, *texts] if lookups_only else texts)


def _question_of(pairs: Sequence[tuple[ToolCall, ToolResult]], earlier: Sequence[Mapping[str, Any]]) -> str | None:
    """Return the confirmation question when a preparing tool is a change that waits for the yes, such as create_patient."""
    if len(pairs) != 1:
        return None
    output = pairs[0][1].output
    if isinstance(output, dict) and output.get("error_code") in (CONFIRMATION_REQUIRED, CONFIRMATION_STILL_REQUIRED):
        return confirmation_text(output, earlier)
    return None
