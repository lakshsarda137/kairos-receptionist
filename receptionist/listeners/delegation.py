"""Delegation runner: runs the backend model for each delegation from GPT-Live and sends the result to GPT-Live.

PRD, Components 2: "A delegation event contains only an ID. For each delegation event, the server
builds the backend request from the stored transcript. The server runs the backend model with the
tools and sends the result to GPT-Live."

Sources (docs/api_notes.md, question 3, quotes each source)
-----------------------------------------------------------
- Delegation guide, "Receive a client delegation"
  (https://developers.openai.com/api/docs/guides/live-delegation?delegation-mode=client#receive-a-client-delegation):
  the event session.delegation.created has "delegation": {"id", "type", "target"}.
  "Save `event.delegation.id` and include it unchanged in updates about this task."
- Delegation guide, "Keep the conversation context in your application": the event "does **not**
  contain the user's utterance or task text. Use the transcript events and application state to work
  out what the user wants." The runner reads the transcript from read_transcript() in transcript.py.
- Delegation guide, "Send the right kind of update"
  (https://developers.openai.com/api/docs/guides/live-delegation#send-the-right-kind-of-update):
  the result is a session.commentary.append message with event_id, delegation_id and content.
  "All three use a plain-string `content`, limited to 500 tokens per append."
  "You can send multiple updates with the same client delegation ID."
- Delegation guide, "Shared optimizations": "Independent lookup calls can run together."
- Prompting guide, "Interruptions" (https://developers.openai.com/api/docs/guides/live-prompting#interruptions):
  "Stopping speech leaves backend work running. If the user changes the task, update the
  application's active work too."

Steps for one delegation
------------------------
1. on_session_event() starts one asyncio task for each new delegation ID. The sideband loop in
   sideband.py waits for each listener, so the backend work runs in the task and not in the listener call.
2. The task reads the stored transcript. The task waits up to TRANSCRIPT_WAIT_SECONDS for new caller
   text, because GPT-Live can send a delegation event before the transcript delta of the last caller words.
3. The backend model gets every tool of every workflow in each request. No request only chooses a workflow.
   In the first request of a call, each tool has the required argument "task" with the names of the workflows that
   have the tool. The first prompt lists the workflows. The server reads "task" and starts the workflow.
   A later request gets the prompt of the current workflow and the tools without "task".
   When the backend model calls a tool outside the current workflow, the server changes to the workflow that has the called tools.
   Every tool in every request breaks a part of PRD latency requirement 4 ("only the tools of the current workflow").
   The reason is the time. Before, a tool named choose_workflow changed the workflow. In the calls of 15 December 2026,
   11 of 55 backend requests only called choose_workflow, also with the name of the current workflow.
4. The workflow prompt ends with the tool calls and the tool results of the earlier delegations of
   the call (EARLIER_RESULTS_NOTE). The backend model gets only the transcript as conversation, so
   without the note the backend model would not know a result that the receptionist did not speak,
   for example the open times of an earlier lookup. STEP_NOTE comes after the results. Without STEP_NOTE, the
   backend model often started the steps of the workflow again after the caller had picked a time.
   A change of the workflow is a changed request: the runner discards the stored
   write, cancels the older running delegations of the call and continues with the new workflow.
   The runner never cancels a delegation whose write has started. The delegation finishes and sends the result of
   the write to GPT-Live, because the caller must hear that the change was made.
5. The runner runs every tool call of one backend response at the same time with asyncio.gather()
   (PRD, Latency requirement 5). The runner refuses each patient ID and each appointment ID that was not
   verified in the current call (receptionist/verified_ids.py). Before a write tool runs, the runner checks the confirmation with
   receptionist/pending_writes.py. The runner sends the tool results back to the backend model.
6. The runner sends the reply text of the backend model to GPT-Live with session.commentary.append
   and the original delegation ID. The runner then calls delays.tool_result_sent(call, delegation_id).

Direct results
--------------
After the tools run, the runner sends the tool results to GPT-Live as text, and GPT-Live says the answer in
GPT-Live's own words. The rule is the same for every workflow. receptionist/direct_results.py writes the text and
lists the cases in which the backend model must continue, for example after an error. The runner then sends
the tool results to the backend model.

The reason of an old appointment
--------------------------------
The caller gives the reason for a new visit. When a write tool of the workflow has the argument "reason",
the runner removes the reason of each appointment record from the tool results for the backend model.
The other workflows get the reason, for example to repeat the details before a cancellation.

The runner writes each step to the call log with write_record() (receptionist/listeners/call_log.py).

The state of each call is stored on the Call object, not in the delegation listener module.
load_listeners() creates a new module object each time, so other code can hold a different module
object of the delegation listener.
"""

import asyncio
import dataclasses
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Awaitable, Sequence

from receptionist import sector as sector_module
from receptionist import workflows
from receptionist.backend import BackendClient, BackendResult, Message, ToolCall, ToolResult, create_backend_client
from receptionist.direct_results import change_details, confirmation_text, direct_text, status_text
from receptionist.listeners import delays
from receptionist.listeners.call_log import write_record
from receptionist.listeners.transcript import read_transcript
from receptionist.tool_text import MAX_CONTENT_CHARACTERS, split_content, without_appointment_reasons
from receptionist.pending_writes import (
    CONFIRMATION_REQUIRED,
    CONFIRMATION_STILL_REQUIRED,
    RUN,
    STORE,
    WAIT,
    PendingWrite,
    PendingWrites,
    confirmation_request,
    details_missing_result,
    missing_details,
    next_change_result,
    same_details,
    waiting_result,
)
from receptionist.tools import READ, Tool, ToolSet
from receptionist.verified_ids import PATIENT_ID, VerifiedIds, needs_patient_id, not_verified_result, only_patient_id
from receptionist.workflows import SelectedWorkflow, WorkflowSet

log = logging.getLogger(__name__)

DELEGATION_CREATED = "session.delegation.created"

# The argument that each tool has in the first request of a call. The value is a workflow name. No adapter tool may have the argument.
TASK_ARGUMENT = "task"

# A reply to the confirmation question with at most this many words, such as "yes, please book it", asks for no further change.
MAX_PLAIN_YES_WORDS = 5

# The most backend requests for one delegation after the first request. The runner stops a delegation
# after MAX_BACKEND_ROUNDS requests, even when the backend model still requests tool calls.
MAX_BACKEND_ROUNDS = 6

# The longest wait for new caller text at the start of a delegation, and the time between two checks.
TRANSCRIPT_WAIT_SECONDS = 0.5
TRANSCRIPT_POLL_SECONDS = 0.02

# The longest description of a workflow in the first prompt, in characters.
MAX_DESCRIPTION_CHARACTERS = 160

# The name of the attribute on the Call object that holds the state of the delegation listener.
STATE_ATTRIBUTE = "delegation_state"

EMERGENCY_NOTE = """The emergency rules come before every other instruction. When the caller's latest words fit a rule with 911,
call no tool, and answer only that the caller must hang up and call nine one one now.

{rules}"""

FIRST_PROMPT = """Answer the caller's latest request in the conversation with the tools.
Each tool has the argument "task". Give the name of the task that fits the request. Use only the tools of the task. The tasks are:
{tasks}
The tools of each task are:
{task_tools}
One response must hold every tool call of the request, because the caller waits for each response.
Call the patient lookup together with each other tool that the request needs, such as the open times. Do not wait for the result of the patient lookup.
When a required argument is missing, ask the caller for the detail in one short sentence.
When no task fits the request, call no tool. Say in one short sentence that you cannot do the request, and offer to give the staff a message.
Never state an office hour, a price or an open appointment time."""

# The instruction after the conversation of the first request. With the same sentences only in the prompt, the backend
# model called one tool in about 3 of 10 first responses, and each missing tool needed one more request.
FIRST_INSTRUCTION = """Answer with every tool call that the request needs now, all in one response:
- the patient lookup, when the caller has given the name and the date of birth,
- the lookup of the open times, when the caller wants a new time,
- each other tool of the task whose details the caller has given. Leave out the patient ID. The server fills in the ID from the patient lookup.
When no task fits the request, call no tool. Offer a message for the staff, and save the message only after the caller agrees."""
FILLED_IN_ID = "Leave out the ID. The server fills in the ID from the result of find_patient in the same response."

# The last instruction of each later request. The sentences about the results are only in a prompt with earlier results.
STEP_NOTE = """How to answer the caller's latest words:
{results_note}- When the caller asks for several changes, call the tool for each change in the same response. The server asks for each yes.
- An open time that the receptionist offered is not an appointment. When the caller accepts, takes or keeps an offered time, call the tool that books the time.
- When the caller has chosen what to book, change, cancel or send, call the tool for the change now. The tool changes nothing yet. The server then asks the caller for a yes, so never ask for the yes yourself.
- When the caller asks for something outside the task, call the tool for the new request. Every office tool is available.
- Call save_staff_summary only when the caller asks for the staff, or agrees to a message for the staff.
- When no tool can do the request, say so in one short sentence, and offer to give the staff a message."""

# The instruction after the conversation of each later request. Without the instruction, the backend model often called only one tool
# for a sentence with two changes, such as "cancel the one on Monday and keep the Tuesday one" (call of 2026-12-19 12:44).
LATER_INSTRUCTION = """Read the caller's latest words again and count the requests in the words. Answer with one tool call for each request, all in one response.
Example: the caller says "cancel my old appointment and keep the new time". The response has two tool calls: the cancellation of the old appointment, and the booking of the new time, when the new time is not booked yet."""

RESULTS_NOTE = (
    "- The conversation is already past some steps of the task. The results above complete each step that needs the results. "
    "Never look up a patient, a day or a time again that the results above contain. Use the IDs from the results.\n"
)

EARLIER_RESULTS_NOTE = (
    "Tool results of earlier requests in this call, oldest first. Use these results as known facts. "
    "A later booking can take an open time; the server checks the time again.\n{results}"
)

NEXT_CHANGES_NOTE = (
    "The caller also asked for these changes, which are not made: {changes}. After each change, the server asks the caller for a yes "
    "to the next change. When no write waits for a yes, call the tool for the next change now."
)

# The longest text of the earlier tool results in one prompt. Older results are left out first.
MAX_EARLIER_RESULTS_CHARACTERS = 6000

PENDING_NOTE = (
    "A write waits for the caller's yes: {tool} with the arguments {arguments}. "
    "Only a clear yes to the details counts, such as \"yes\" or \"yes, please\". "
    "\"Okay\" and \"sounds good\" are also a clear yes, but only directly after the question for the yes. "
    "When the caller says a clear yes after the reading of the details, call {tool} again with the same arguments. "
    "A thank-you alone, a goodbye alone or a question is not a yes. For any answer that is not a clear yes, do not call {tool}. "
    "When the caller asks a question, answer the question first. "
    "Read the details and ask the caller again to say yes."
)

# GPT-Live speaks a commentary message in GPT-Live's own words. The texts below are for the error cases.
ERROR_TEXT = (
    "The office system could not finish the request. Tell the caller that you cannot finish the request now. "
    "Offer to give the staff a message."
)
NO_ANSWER_TEXT = (
    "The office system returned no answer. Say that you do not have the information. "
    "Offer to give the staff a message."
)
NO_SPEECH_TEXT = "The server has no caller speech for the request. Ask the caller to say the request again."


def _check_task_argument(loaded: WorkflowSet) -> None:
    for selected in loaded:
        for tool in selected.tools:
            if TASK_ARGUMENT in tool.parameters.get("properties", {}):
                raise SystemExit(
                    f"Workflow error: the tool '{tool.name}' has an argument named '{TASK_ARGUMENT}'. "
                    f"The delegation runner uses the argument '{TASK_ARGUMENT}' for the workflow. Rename the argument of the adapter tool."
                )


# The server imports the delegation listener module once at start, in load_listeners(). load_workflows_at_start() reads
# every workflow file. A bad workflow file stops the server with a message that starts with "Workflow error:".
workflow_set: WorkflowSet = workflows.load_workflows_at_start()
_check_task_argument(workflow_set)

# The backend model client. The first delegation creates the client from the settings in .env.
# Tests set a fake client here.
backend_client: BackendClient | None = None


def _backend() -> BackendClient:
    global backend_client
    if backend_client is None:
        backend_client = create_backend_client()
    return backend_client


@dataclass
class _Running:
    number: int
    task: asyncio.Task
    # True from the start of a confirmed write to the end of the delegation. A newer request then does not cancel the delegation.
    write_started: bool = False


@dataclass
class _CallState:
    workflow: str | None = None
    pending: PendingWrites = field(default_factory=PendingWrites)
    # The patient IDs and the appointment IDs that the caller can use in this call.
    verified: VerifiedIds = field(default_factory=VerifiedIds)
    running: dict[str, _Running] = field(default_factory=dict)
    # The task that opens the backend connection at the start of the call. The record keeps the task alive.
    warm_up: asyncio.Task | None = None
    seen: set[str] = field(default_factory=set)
    started: int = 0
    # The number of characters of caller text at the start of the last delegation.
    caller_characters: int = 0
    # Each tool call of the call, with the arguments and the result, oldest first.
    tool_history: list[dict] = field(default_factory=list)
    # The delegations whose write call got STORE or WAIT, with the stored write. The result of each such
    # delegation is a confirmation question. send_result() saves the reading mark before the server sends the question.
    asking_for_yes: dict[str, PendingWrite] = field(default_factory=dict)
    # The further changes of a request with several changes: the tool name and the arguments, in the order of the request.
    next_changes: list[tuple[str, dict]] = field(default_factory=list)
    # True while the runner handles a response that repeats the stored write: the caller answered the confirmation question.
    answers_question: bool = False
    # The text of each change that was made in the call.
    changes_made: list[str] = field(default_factory=list)


def _state(call) -> _CallState:
    state = getattr(call, STATE_ATTRIBUTE, None)
    if state is None:
        state = _CallState()
        setattr(call, STATE_ATTRIBUTE, state)
    return state


def running_tasks(call) -> list[asyncio.Task]:
    """Return the tasks of the delegations of the call that have not finished."""
    return [running.task for running in _state(call).running.values() if not running.task.done()]


def current_workflow(call) -> str | None:
    """Return the name of the current workflow of the call, or None before the first tool call."""
    return _state(call).workflow


def pending_write(call):
    """Return the stored write of the call (a PendingWrite record), or None."""
    return _state(call).pending.current


# ---------------------------------------------------------------- the backend request


def build_conversation(transcript: Sequence[dict]) -> list[Message]:
    """Return the transcript entries from the first caller entry to the last caller entry as Message records.

    The Amazon Bedrock Converse API requires a first message with the role "user", so the
    greeting before the first caller entry is left out. Receptionist speech after the last caller
    entry is left out too, so the last message is the caller's latest speech.
    """
    entries = [entry for entry in transcript if entry["text"]]
    caller_indexes = [index for index, entry in enumerate(entries) if entry["speaker"] == "caller"]
    if not caller_indexes:
        return []
    return [
        Message(role="user" if entry["speaker"] == "caller" else "assistant", text=entry["text"])
        for entry in entries[caller_indexes[0] : caller_indexes[-1] + 1]
    ]


def _caller_characters(transcript: Sequence[dict]) -> int:
    return sum(len(entry["text"]) for entry in transcript if entry["speaker"] == "caller")


async def _read_transcript_after_caller_speech(call, state: _CallState) -> list[dict]:
    """Return the transcript. Wait up to TRANSCRIPT_WAIT_SECONDS when the transcript has no new caller text since the last delegation."""
    deadline = time.monotonic() + TRANSCRIPT_WAIT_SECONDS
    transcript = read_transcript(call)
    while _caller_characters(transcript) <= state.caller_characters and time.monotonic() < deadline:
        await asyncio.sleep(TRANSCRIPT_POLL_SECONDS)
        transcript = read_transcript(call)
    state.caller_characters = max(state.caller_characters, _caller_characters(transcript))
    return transcript


def _description(selected: SelectedWorkflow) -> str:
    """Return the first line of the workflow prompt, as the description of the workflow."""
    first_line = next((line.strip() for line in selected.prompt.splitlines() if line.strip()), selected.name)
    return first_line[:MAX_DESCRIPTION_CHARACTERS]


def _emergency_text() -> str:
    """Return the emergency rules of the sector for the backend model.

    Without the rules, the backend model told a caller with a swollen face to contact a dentist, and GPT-Live repeated
    the sentence in place of the 911 instruction (scripted call 08 of 2026-12-19).
    """
    return EMERGENCY_NOTE.format(rules=sector_module.render_emergency_rules(sector_module.current_sector().emergency_rules))


def _first_prompt() -> str:
    tasks = "\n".join(f"- {selected.name}: {_description(selected)}" for selected in workflow_set)
    task_tools = "\n".join(
        f"- {selected.name}: {', '.join(selected.tools.names()) or '(no tools)'}" for selected in workflow_set
    )
    return f"{_emergency_text()}\n\n{FIRST_PROMPT.format(tasks=tasks, task_tools=task_tools)}"


def _all_tools() -> ToolSet:
    """Return the tools of every workflow once, in workflow order."""
    seen: dict[str, Tool] = {}
    for selected in workflow_set:
        for tool in selected.tools:
            seen.setdefault(tool.name, tool)
    return ToolSet(seen.values())


def _first_tools() -> ToolSet:
    """Return the tools of every workflow, each with the required argument "task": the names of the workflows that have the tool.

    The patient ID is optional, because the server fills in the ID (receptionist/verified_ids.py).
    """
    tools = []
    for tool in _all_tools():
        names = [selected.name for selected in workflow_set if tool.name in selected.tools]
        task = {"type": "string", "enum": names, "description": "The name of the task."}
        properties = {TASK_ARGUMENT: task, **tool.parameters.get("properties", {})}
        if PATIENT_ID in properties:
            properties[PATIENT_ID] = {**properties[PATIENT_ID], "description": FILLED_IN_ID}
        required = [TASK_ARGUMENT, *(name for name in tool.parameters.get("required", []) if name != PATIENT_ID)]
        parameters = {**tool.parameters, "properties": properties, "required": required}
        tools.append(dataclasses.replace(tool, parameters=parameters))
    return ToolSet(tools)


def _workflow_of(tool_calls: Sequence[ToolCall], current: str | None) -> str | None:
    """Return the name of the workflow for the tool calls of one response.

    The argument "task" of a tool call names the workflow. Without the argument, the current workflow stays when the workflow
    has every called tool. Otherwise the function returns the first workflow with every called tool. When no workflow has
    every called tool, the current workflow stays, or the first workflow with one of the tools starts.
    """
    for tool_call in tool_calls:
        if tool_call.arguments.get(TASK_ARGUMENT) in workflow_set:
            return tool_call.arguments[TASK_ARGUMENT]
    names = {tool_call.name for tool_call in tool_calls}
    if current in workflow_set and names <= set(workflow_set.select(current).tools.names()):
        return current
    complete = [selected.name for selected in workflow_set if names <= set(selected.tools.names())]
    if complete:
        return complete[0]
    if current in workflow_set:
        return current
    return next((selected.name for selected in workflow_set if names & set(selected.tools.names())), None)


def _without_task(tool_calls: Sequence[ToolCall]) -> list[ToolCall]:
    """Return the tool calls without the argument "task", which no tool function has."""
    return [
        dataclasses.replace(tool_call, arguments={key: value for key, value in tool_call.arguments.items() if key != TASK_ARGUMENT})
        for tool_call in tool_calls
    ]


def earlier_results_text(history: Sequence[dict], limit: int | None = None) -> str:
    """Return the earlier tool results as one JSON line each, newest last, at most limit characters."""
    if limit is None:
        limit = MAX_EARLIER_RESULTS_CHARACTERS
    lines: list[str] = []
    used = 0
    for entry in reversed(history):
        line = json.dumps(entry, ensure_ascii=False, default=str)
        if used + len(line) + 1 > limit:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(reversed(lines))


def _remember_tool_results(state: _CallState, tool_calls: Sequence[ToolCall], tool_results: Sequence[ToolResult]) -> None:
    for tool_call, tool_result in zip(tool_calls, tool_results):
        state.tool_history.append({"tool": tool_call.name, "arguments": dict(tool_call.arguments), "result": tool_result.output})


def _takes_a_reason(selected: SelectedWorkflow) -> bool:
    """Return True when a write tool of the workflow has the argument "reason"."""
    return any(tool.is_write and "reason" in tool.parameters.get("properties", {}) for tool in selected.tools)


def _results_for_backend(selected: SelectedWorkflow, tool_results: Sequence[ToolResult]) -> list[ToolResult]:
    """Return the tool results for the backend model. A workflow that takes a reason gets no reason of an appointment record."""
    if not _takes_a_reason(selected):
        return list(tool_results)
    return [dataclasses.replace(item, output=without_appointment_reasons(item.output)) for item in tool_results]


def _is_stored_write_result(entry: dict, stored: PendingWrite) -> bool:
    """Return True when the history entry is a STORE or WAIT result of the stored write."""
    result = entry.get("result")
    return (
        entry.get("tool") == stored.tool_name
        and isinstance(result, dict)
        and result.get("error_code") in (CONFIRMATION_REQUIRED, CONFIRMATION_STILL_REQUIRED)
        and same_details(entry.get("arguments") or {}, stored.arguments)
    )


def _workflow_prompt(selected: SelectedWorkflow, state: _CallState) -> str:
    """Return the workflow prompt with the notes.

    While a write is pending, the earlier results leave out the STORE and WAIT results of the stored
    write. PENDING_NOTE states the stored write. With both texts in one prompt, the OpenAI backend model
    answered in 7 to 12 seconds. Without one of the two texts, the same request took 1 to 2 seconds.
    """
    parts = [_emergency_text(), selected.prompt]
    history = state.tool_history
    if state.pending.current is not None:
        history = [entry for entry in history if not _is_stored_write_result(entry, state.pending.current)]
    if _takes_a_reason(selected):
        history = [{**entry, "result": without_appointment_reasons(entry.get("result"))} for entry in history]
    if history:
        parts.append(EARLIER_RESULTS_NOTE.format(results=earlier_results_text(history)))
    parts.append(STEP_NOTE.format(results_note=RESULTS_NOTE if history else ""))
    stored = state.pending.current
    if stored is not None:
        arguments = json.dumps(stored.arguments, sort_keys=True)
        parts.append(PENDING_NOTE.format(tool=stored.tool_name, arguments=arguments))
    if state.next_changes:
        changes = "; ".join(f"{name} with the arguments {json.dumps(arguments, sort_keys=True)}" for name, arguments in state.next_changes)
        parts.append(NEXT_CHANGES_NOTE.format(changes=changes))
    return "\n\n".join(parts)


async def _request(call, delegation_id: str, step: str, request: Awaitable[BackendResult]) -> BackendResult:
    """Wait for one backend request. Write the time, the token counts, the requested tool names and the arguments to the call log.

    tool_arguments has one argument dict for each name in tool_calls, in the same order.
    The replay tests (replay/saved_call.py) read the arguments and call each tool with the saved arguments.
    """
    result = await request
    write_record(
        call, "delegation_backend", delegation_id=delegation_id, step=step, provider=result.provider,
        model=result.model, duration_ms=round(result.duration_ms, 1), provider_latency_ms=result.provider_latency_ms,
        input_tokens=result.input_tokens, output_tokens=result.output_tokens, reasoning_tokens=result.reasoning_tokens,
        requests_sent=result.requests_sent, answer_from=result.answer_from,
        tool_calls=[tool_call.name for tool_call in result.tool_calls],
        tool_arguments=[dict(tool_call.arguments) for tool_call in result.tool_calls],
    )
    return result


# ---------------------------------------------------------------- a changed request


def _cancel_older(call, state: _CallState, delegation_id: str, number: int) -> None:
    """Cancel each running delegation of the call that started before delegation number `number`.

    A delegation whose write has started is not cancelled. A cancelled task stops an async tool in the middle of the write.
    A plain tool runs in a thread and finishes the write, but GPT-Live and the call log would not get the result.
    """
    for other_id, running in list(state.running.items()):
        if running.number < number and not running.task.done():
            if running.write_started:
                write_record(call, "delegation_kept", delegation_id=other_id, newer_delegation_id=delegation_id)
                log.info("Call %s: delegation %s did not cancel delegation %s, because a write has started", call.session_id, delegation_id, other_id)
                continue
            running.task.cancel()
            log.info("Call %s: delegation %s cancelled delegation %s", call.session_id, delegation_id, other_id)


def _record_discard(call, delegation_id: str, discarded, reason: str) -> None:
    write_record(
        call, "delegation_write", action="discarded", delegation_id=delegation_id, tool=discarded.tool_name,
        arguments=discarded.arguments, stored_by=discarded.delegation_id, reason=reason,
    )


def _repeats_the_stored_write(state: _CallState, tool_calls: Sequence[ToolCall]) -> bool:
    stored = state.pending.current
    return stored is not None and any(
        tool_call.name == stored.tool_name and same_details(tool_call.arguments, stored.arguments) for tool_call in tool_calls
    )


def _change_workflow(call, state: _CallState, delegation_id: str, number: int, name: str, tool_calls: Sequence[ToolCall]) -> None:
    """Set the current workflow. A change from another workflow discards the stored write and cancels older delegations.

    A tool call that repeats the stored write is the answer to the confirmation question, so the stored write stays.
    """
    previous = state.workflow
    state.workflow = name
    write_record(call, "delegation_workflow", delegation_id=delegation_id, workflow=name, previous=previous)
    if previous is None or _repeats_the_stored_write(state, tool_calls):
        return
    if any(tool_call.name in _all_tools() and _all_tools().get(tool_call.name).is_write for tool_call in tool_calls):
        # The caller asks for another change. state.pending.check() replaces the stored write, and the runner keeps the stored write as the next change.
        _cancel_older(call, state, delegation_id, number)
        return
    state.next_changes.clear()
    discarded = state.pending.discard()
    if discarded is not None:
        _record_discard(call, delegation_id, discarded, reason="the caller changed the request")
    _cancel_older(call, state, delegation_id, number)


# ---------------------------------------------------------------- tool calls


def _error_result(tool_call: ToolCall, error_code: str, message: str) -> ToolResult:
    return ToolResult(call_id=tool_call.call_id, output={"ok": False, "error_code": error_code, "error": message})


async def _run_tool_call(
    call, state: _CallState, delegation_id: str, number: int, tool_call: ToolCall, tools: ToolSet, write_allowed: bool
) -> ToolResult:
    name = tool_call.name
    if name not in tools:
        return _error_result(
            tool_call, "unknown_tool", f"No tool has the name {name}. The tools are: {', '.join(tools.names())}."
        )

    tool = tools.get(name)
    arguments = tool_call.arguments
    unverified = [PATIENT_ID] if needs_patient_id(tool, arguments) else state.verified.unverified(arguments)
    if unverified:
        write_record(call, "delegation_unverified_id", delegation_id=delegation_id, tool=name, fields=unverified)
        return ToolResult(call_id=tool_call.call_id, output=not_verified_result(name, unverified))
    check = None
    if tool.is_write:
        missing = missing_details(tool.parameters, arguments)
        if missing:
            # The caller must not hear a confirmation question for an incomplete change (scripted call 04 of 2026-12-19).
            write_record(call, "delegation_write", action="incomplete", delegation_id=delegation_id, tool=name, missing=missing)
            return ToolResult(call_id=tool_call.call_id, output=details_missing_result(name, missing))
        if not write_allowed:
            words = next((entry["text"] for entry in reversed(read_transcript(call)) if entry["speaker"] == "caller"), "")
            if state.answers_question and len(words.split()) <= MAX_PLAIN_YES_WORDS:
                # The caller only said yes. The backend model invented the further change.
                return _error_result(tool_call, "not_requested", f"The server did not run {name}. The caller only answered the question about the other change.")
            if not any(name == other and same_details(arguments, details) for other, details in state.next_changes):
                state.next_changes.append((name, dict(arguments)))
                write_record(call, "delegation_write", action="next", delegation_id=delegation_id, tool=name, arguments=dict(arguments))
            return ToolResult(call_id=tool_call.call_id, output=next_change_result(name, arguments))
        check = state.pending.check(name, arguments, delegation_id, read_transcript(call))
        if check.replaced is not None:
            other_change = check.replaced.tool_name != name
            _record_discard(
                call, delegation_id, check.replaced, reason="the server asks about the change later" if other_change else "the details changed"
            )
            if other_change:
                # The caller did not take back the stored change. The server asks for a new yes after the new change.
                state.next_changes.append((check.replaced.tool_name, dict(check.replaced.arguments)))
            _cancel_older(call, state, delegation_id, number)
        # A change that the server asks about now is no further change.
        state.next_changes = [item for item in state.next_changes if not (item[0] == name and same_details(item[1], arguments))]
        if check.action in (STORE, WAIT):
            state.asking_for_yes[delegation_id] = check.write
        if check.action == STORE:
            write_record(call, "delegation_write", action="stored", delegation_id=delegation_id, tool=name, arguments=dict(arguments))
            return ToolResult(call_id=tool_call.call_id, output=confirmation_request(name, arguments))
        if check.action == WAIT:
            write_record(call, "delegation_write", action="waiting", delegation_id=delegation_id, tool=name, arguments=dict(arguments), caller_reply=check.caller_reply)
            return ToolResult(call_id=tool_call.call_id, output=waiting_result(name, arguments, check.caller_reply))
        # RUN: the write runs with the arguments that the receptionist read to the caller.
        arguments = check.write.arguments
        # No await is between the check and the mark, so no other delegation can cancel this delegation in between.
        if delegation_id in state.running:
            state.running[delegation_id].write_started = True

    start = time.perf_counter()
    try:
        output = await tools.call(name, arguments)
        state.verified.add_from_result(tool, output)
        is_error = False
    except Exception as error:
        output = f"The tool {name} failed with {type(error).__name__}: {error}"
        is_error = True
    duration_ms = round((time.perf_counter() - start) * 1000.0, 1)
    write_record(
        call, "delegation_tool", delegation_id=delegation_id, tool=name, access=tool.access,
        duration_ms=duration_ms, is_error=is_error,
    )
    if check is not None and check.action == RUN:
        write_record(
            call, "delegation_write", action="ran", delegation_id=delegation_id, tool=name,
            arguments=dict(arguments), stored_by=check.write.delegation_id, is_error=is_error,
        )
    return ToolResult(call_id=tool_call.call_id, output=output, is_error=is_error)


async def run_tool_calls(
    call, state: _CallState, delegation_id: str, number: int, tool_calls: Sequence[ToolCall], tools: ToolSet
) -> tuple[list[ToolCall], list[ToolResult]]:
    """Run every tool call of one backend response at the same time. Return the tool calls and the results in the order of the calls.

    When a tool call needs a patient ID and has no patient ID, the patient lookups of the response run first.
    The other tool calls then get the ID of the one patient that the lookups found.
    The runner checks the confirmation for one write call of one response: the call that repeats the stored write, or the first write call.
    The server keeps each other write call in state.next_changes and asks about the next change after the first change is made.
    """
    tool_calls = list(tool_calls)
    records = [tools.get(tool_call.name) if tool_call.name in tools else None for tool_call in tool_calls]
    writes = [index for index, tool in enumerate(records) if tool is not None and tool.is_write]
    # sort() keeps the order of equal items, so the first write call stays first when no call repeats the stored write.
    writes.sort(key=lambda index: not _repeats_the_stored_write(state, [tool_calls[index]]))
    state.answers_question = _repeats_the_stored_write(state, tool_calls)
    results: dict[int, ToolResult] = {}

    async def run(indexes: Sequence[int]) -> None:
        outputs = await asyncio.gather(*(
            _run_tool_call(call, state, delegation_id, number, tool_calls[index], tools, write_allowed=index not in writes[1:])
            for index in indexes
        ))
        results.update(zip(indexes, outputs))

    without_id = [index for index, tool in enumerate(records) if tool is not None and needs_patient_id(tool, tool_calls[index].arguments)]
    if without_id:
        lookups = [index for index, tool in enumerate(records) if tool is not None and tool.verifies_identity and not tool.is_write]
        await run(lookups)
        patient_id = only_patient_id(results[index].output for index in lookups)
        if patient_id is not None:
            for index in without_id:
                arguments = {**tool_calls[index].arguments, PATIENT_ID: patient_id}
                tool_calls[index] = dataclasses.replace(tool_calls[index], arguments=arguments)
    await run([index for index in range(len(tool_calls)) if index not in results])
    return tool_calls, [results[index] for index in range(len(tool_calls))]


# ---------------------------------------------------------------- after a change


async def _after_changes(
    call, state: _CallState, delegation_id: str, tool_calls: Sequence[ToolCall], tool_results: Sequence[ToolResult],
    earlier: Sequence[dict], tools: ToolSet,
) -> str:
    """Return the text after a change: the changes of the call, the appointments now, and the question about the next change.

    Return an empty text when no change was made.
    """
    made = [
        tool_call for tool_call, tool_result in zip(tool_calls, tool_results)
        if tools.get(tool_call.name).is_write and isinstance(tool_result.output, dict) and tool_result.output.get("ok") is True
    ]
    if not made:
        return ""
    for tool_call in made:
        details = change_details(tool_call.name, tool_call.arguments, earlier)
        state.changes_made.append(details or f"Change: {tool_call.name.replace('_', ' ')}.")
    # The lookup of each patient runs again, so GPT-Live and the backend model get the appointments after the change.
    lookups = []
    for entry in state.tool_history:
        if entry["tool"] in tools and tools.get(entry["tool"]).verifies_identity and not tools.get(entry["tool"]).is_write:
            if isinstance(entry["result"], dict) and entry["result"].get("ok") is True and entry["arguments"] not in lookups:
                lookups.append(entry["arguments"])
                start = time.perf_counter()
                entry["result"] = await tools.call(entry["tool"], entry["arguments"])
                write_record(
                    call, "delegation_tool", delegation_id=delegation_id, tool=entry["tool"], access=READ,
                    duration_ms=round((time.perf_counter() - start) * 1000.0, 1), is_error=False,
                )
    fresh = [entry["result"] for entry in state.tool_history if entry["arguments"] in lookups and tools.get(entry["tool"]).verifies_identity]
    text = status_text(state.changes_made, fresh)
    if state.next_changes and state.pending.current is None:
        name, arguments = state.next_changes.pop(0)
        check = state.pending.check(name, arguments, delegation_id, read_transcript(call))
        state.asking_for_yes[delegation_id] = check.write
        write_record(call, "delegation_write", action="stored", delegation_id=delegation_id, tool=name, arguments=dict(arguments))
        output = confirmation_request(name, arguments)
        question = confirmation_text(output, state.tool_history)
        state.tool_history.append({"tool": name, "arguments": dict(arguments), "result": output})
        text += " The next change of the caller: " + (question or f"Ask the caller to say yes to this change: {name.replace('_', ' ')}.")
    return text


# ---------------------------------------------------------------- one delegation


async def _answer(call, state: _CallState, delegation_id: str, number: int) -> str:
    """Run the backend model for one delegation. Return the reply text for GPT-Live."""
    transcript = await _read_transcript_after_caller_speech(call, state)
    conversation = build_conversation(transcript)
    if not conversation:
        return NO_SPEECH_TEXT
    client = _backend()

    all_tools = _all_tools()
    if state.workflow in workflow_set:
        selected = workflow_set.select(state.workflow)
        result = await _request(call, delegation_id, selected.name, client.respond(_workflow_prompt(selected, state), conversation, all_tools, LATER_INSTRUCTION))
    else:
        result = await _request(call, delegation_id, "first", client.respond(_first_prompt(), conversation, _first_tools(), FIRST_INSTRUCTION))
    for _ in range(MAX_BACKEND_ROUNDS):
        name = _workflow_of(result.tool_calls, state.workflow) if result.tool_calls else None
        if name is None:
            # The response has no tool call. The reply text can also say that no workflow fits the request
            # (PRD, Requests outside the workflows 3).
            return result.text
        if name != state.workflow:
            _change_workflow(call, state, delegation_id, number, name, _without_task(result.tool_calls))
            # A follow-up request of this response gets the prompt of the new workflow.
            result = dataclasses.replace(result, prompt=_workflow_prompt(workflow_set.select(name), state), tools=all_tools)
        selected = workflow_set.select(name)
        tool_calls, tool_results = await run_tool_calls(
            call, state, delegation_id, number, _without_task(result.tool_calls), all_tools
        )
        earlier = list(state.tool_history)
        _remember_tool_results(state, tool_calls, tool_results)
        backend_results = _results_for_backend(selected, tool_results)
        direct = direct_text(all_tools, tool_calls, backend_results, earlier)
        if direct is not None:
            write_record(
                call, "delegation_direct_result", delegation_id=delegation_id, workflow=selected.name,
                tools=[tool_call.name for tool_call in tool_calls],
            )
            return f"{direct} {await _after_changes(call, state, delegation_id, tool_calls, tool_results, earlier, all_tools)}".strip()
        request = client.send_tool_results(result, backend_results)
        result = await _request(call, delegation_id, selected.name, request)
    write_record(call, "delegation_error", delegation_id=delegation_id, error=f"more than {MAX_BACKEND_ROUNDS} backend rounds")
    return result.text


async def send_result(call, delegation_id: str, text: str) -> None:
    """Send the text to GPT-Live with session.commentary.append and the delegation ID. Then record the tool delay."""
    text = text.strip() or NO_ANSWER_TEXT
    if call.sideband is None:
        log.warning("Call %s: delegation %s has a result, but the sideband is not open", call.session_id, delegation_id)
        write_record(call, "delegation_error", delegation_id=delegation_id, error="the sideband is not open")
        return
    question_for = _state(call).asking_for_yes.pop(delegation_id, None)
    if question_for is not None:
        # The result asks the caller for the yes. Receptionist speech after this moment can be the reading.
        _state(call).pending.question_sent(question_for, read_transcript(call))
    parts = split_content(text)
    for index, part in enumerate(parts, start=1):
        try:
            await call.sideband.session.commentary.append(
                event_id=f"result_{delegation_id}_{index}", delegation_id=delegation_id, content=part
            )
        except Exception as error:
            log.error("Call %s: sending the result of delegation %s failed: %s", call.session_id, delegation_id, type(error).__name__)
            write_record(call, "delegation_error", delegation_id=delegation_id, error=f"sending the result failed: {type(error).__name__}")
            return
    tool_delay_ms = await delays.tool_result_sent(call, delegation_id)
    write_record(
        call, "delegation_result", delegation_id=delegation_id, parts=len(parts), characters=len(text),
        tool_delay_ms=tool_delay_ms,
    )


async def _run(call, delegation_id: str, number: int) -> None:
    state = _state(call)
    write_record(call, "delegation_start", delegation_id=delegation_id, workflow=state.workflow)
    try:
        text = await _answer(call, state, delegation_id, number)
    except asyncio.CancelledError:
        state.asking_for_yes.pop(delegation_id, None)
        write_record(call, "delegation_cancelled", delegation_id=delegation_id)
        log.info("Call %s: delegation %s cancelled", call.session_id, delegation_id)
        raise
    except Exception as error:
        # The message of a provider error can repeat part of the API key, so the log gets only the error type.
        log.error("Call %s: delegation %s failed: %s", call.session_id, delegation_id, type(error).__name__)
        write_record(call, "delegation_error", delegation_id=delegation_id, error=type(error).__name__)
        # The error text is not a confirmation question.
        state.asking_for_yes.pop(delegation_id, None)
        text = ERROR_TEXT
    await send_result(call, delegation_id, text)


# ---------------------------------------------------------------- listener functions


async def _warm_up() -> None:
    """Create the backend client and open the connection, so the first backend request of the call does not wait for both."""
    try:
        warm_up = getattr(_backend(), "warm_up", None)
        if warm_up is not None:
            await warm_up()
    except Exception as error:
        log.info("The backend connection did not open at the start of the call: %s", type(error).__name__)


async def on_call_start(call) -> None:
    """Create the state of the call. Open the backend connection in a task, so the start of the call does not wait."""
    _state(call).warm_up = asyncio.create_task(_warm_up(), name="backend warm-up")


async def on_session_event(call, event: dict) -> None:
    """Start one task for each new session.delegation.created event. Return without waiting for the task."""
    if event.get("type") != DELEGATION_CREATED:
        return
    delegation_id = (event.get("delegation") or {}).get("id")
    if not delegation_id:
        log.warning("Call %s: a delegation event has no delegation ID", call.session_id)
        return
    state = _state(call)
    if delegation_id in state.seen:
        return
    state.seen.add(delegation_id)
    state.started += 1
    task = asyncio.create_task(_run(call, delegation_id, state.started), name=f"delegation {delegation_id}")
    state.running[delegation_id] = _Running(number=state.started, task=task)
    task.add_done_callback(lambda _task, finished_id=delegation_id: state.running.pop(finished_id, None))


async def on_call_end(call) -> None:
    """Cancel every running delegation. After the end of the session, GPT-Live cannot get a result."""
    state = _state(call)
    tasks = [running.task for running in state.running.values() if not running.task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    state.running.clear()
