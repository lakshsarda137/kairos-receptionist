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
3. The first delegation of a call runs the selection step: the backend model gets a short selection
   prompt and one tool, choose_workflow. The prompt lists the workflow names and the first line of
   each workflow prompt. A later delegation of the call skips the selection step.
4. The backend model gets the prompt and the tools of the current workflow, plus choose_workflow.
   choose_workflow with another workflow name is a changed request: the runner discards the stored
   write, cancels the older running delegations of the call and continues with the new workflow.
5. The runner runs every tool call of one backend response at the same time with asyncio.gather()
   (PRD, Latency requirement 5). Before a write tool runs, the runner checks the confirmation with
   receptionist/pending_writes.py. The runner sends the tool results back to the backend model.
6. The runner sends the reply text of the backend model to GPT-Live with session.commentary.append
   and the original delegation ID. The runner then calls delays.tool_result_sent(call, delegation_id).

The runner writes each step to the call log with write_record() (receptionist/listeners/call_log.py).

The state of each call is stored on the Call object, not in the delegation listener module.
load_listeners() creates a new module object each time, so other code can hold a different module
object of the delegation listener.
"""

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Awaitable, Sequence

from receptionist import workflows
from receptionist.backend import BackendClient, BackendResult, Message, ToolCall, ToolResult, create_backend_client
from receptionist.listeners import delays
from receptionist.listeners.call_log import write_record
from receptionist.listeners.transcript import read_transcript
from receptionist.pending_writes import RUN, STORE, WAIT, PendingWrites, confirmation_request, waiting_result
from receptionist.tools import READ, Tool, ToolSet
from receptionist.workflows import SelectedWorkflow, WorkflowSet

log = logging.getLogger(__name__)

DELEGATION_CREATED = "session.delegation.created"

# The name of the tool that selects a workflow. No adapter tool may have the same name.
SELECTION_TOOL_NAME = "choose_workflow"

# The most backend requests for one delegation after the selection step. The runner stops a delegation
# after MAX_BACKEND_ROUNDS requests, even when the backend model still requests tool calls.
MAX_BACKEND_ROUNDS = 6

# The documentation limits content to 500 tokens per append. The server has no tokenizer.
# English text has about 4 characters per token, so 1500 characters is about 375 tokens.
MAX_CONTENT_CHARACTERS = 1500

# The longest wait for new caller text at the start of a delegation, and the time between two checks.
TRANSCRIPT_WAIT_SECONDS = 0.5
TRANSCRIPT_POLL_SECONDS = 0.02

# The longest description of a workflow in the selection prompt, in characters.
MAX_DESCRIPTION_CHARACTERS = 160

# The name of the attribute on the Call object that holds the state of the delegation listener.
STATE_ATTRIBUTE = "delegation_state"

SELECTION_PROMPT = """Choose the task for the caller's latest request in the conversation.
Call choose_workflow with the name of one task. The tasks are:
{tasks}
When no task fits the request, call no tool. Reply in one short sentence. Say that you cannot do the request, and offer to give the staff a message.
Never state an office hour, a price or an open appointment time."""

SWITCH_NOTE = (
    "When the caller's latest request needs a different task, call choose_workflow with the name of the task. "
    "The tasks are: {names}."
)

PENDING_NOTE = (
    "A write waits for the caller's yes: {tool} with the arguments {arguments}. "
    "When the caller says yes to the details, call {tool} again with the same arguments."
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


def _check_selection_tool_name(loaded: WorkflowSet) -> None:
    for selected in loaded:
        if SELECTION_TOOL_NAME in selected.tools:
            raise SystemExit(
                f"Workflow error: the workflow '{selected.name}' uses a tool named '{SELECTION_TOOL_NAME}'. "
                f"The delegation runner uses the name '{SELECTION_TOOL_NAME}' for the workflow selection tool. "
                "Rename the adapter tool."
            )


# The server imports the delegation listener module once at start, in load_listeners(). load_workflows_at_start() reads
# every workflow file. A bad workflow file stops the server with a message that starts with "Workflow error:".
workflow_set: WorkflowSet = workflows.load_workflows_at_start()
_check_selection_tool_name(workflow_set)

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


@dataclass
class _CallState:
    workflow: str | None = None
    pending: PendingWrites = field(default_factory=PendingWrites)
    running: dict[str, _Running] = field(default_factory=dict)
    seen: set[str] = field(default_factory=set)
    started: int = 0
    # The number of characters of caller text at the start of the last delegation.
    caller_characters: int = 0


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
    """Return the name of the current workflow of the call, or None before the first selection."""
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


def _selection_tool() -> Tool:
    names = workflow_set.names()
    return Tool(
        name=SELECTION_TOOL_NAME,
        description="Choose the task for the caller's latest request.",
        parameters={
            "type": "object",
            "properties": {"workflow": {"type": "string", "enum": names, "description": "The name of the task."}},
            "required": ["workflow"],
            "additionalProperties": False,
        },
        access=READ,
        # The runner never calls the function of the selection tool. The runner reads the arguments.
        function=lambda workflow: {"ok": True, "workflow": workflow},
    )


def _selection_prompt() -> str:
    tasks = "\n".join(f"- {selected.name}: {_description(selected)}" for selected in workflow_set)
    return SELECTION_PROMPT.format(tasks=tasks)


def _workflow_prompt(selected: SelectedWorkflow, state: _CallState) -> str:
    parts = [selected.prompt, SWITCH_NOTE.format(names=", ".join(workflow_set.names()))]
    stored = state.pending.current
    if stored is not None:
        arguments = json.dumps(stored.arguments, sort_keys=True)
        parts.append(PENDING_NOTE.format(tool=stored.tool_name, arguments=arguments))
    return "\n\n".join(parts)


def _workflow_tools(selected: SelectedWorkflow) -> ToolSet:
    """Return only the tools of the workflow, plus the selection tool (PRD, Latency requirement 4)."""
    return ToolSet([*selected.tools, _selection_tool()])


async def _request(call, delegation_id: str, step: str, request: Awaitable[BackendResult]) -> BackendResult:
    """Wait for one backend request. Write the time of the request and the requested tool names to the call log."""
    result = await request
    write_record(
        call, "delegation_backend", delegation_id=delegation_id, step=step, provider=result.provider,
        model=result.model, duration_ms=round(result.duration_ms, 1), provider_latency_ms=result.provider_latency_ms,
        tool_calls=[tool_call.name for tool_call in result.tool_calls],
    )
    return result


def _requested_workflow(result: BackendResult, current: str | None) -> str | None:
    """Return the workflow name of a choose_workflow call that names a loaded workflow other than current."""
    for tool_call in result.tool_calls:
        if tool_call.name != SELECTION_TOOL_NAME:
            continue
        name = tool_call.arguments.get("workflow")
        if name in workflow_set and name != current:
            return name
    return None


# ---------------------------------------------------------------- a changed request


def _cancel_older(call, state: _CallState, delegation_id: str, number: int) -> None:
    """Cancel each running delegation of the call that started before delegation number `number`."""
    for other_id, running in list(state.running.items()):
        if running.number < number and not running.task.done():
            running.task.cancel()
            log.info("Call %s: delegation %s cancelled delegation %s", call.session_id, delegation_id, other_id)


def _record_discard(call, delegation_id: str, discarded, reason: str) -> None:
    write_record(
        call, "delegation_write", action="discarded", delegation_id=delegation_id, tool=discarded.tool_name,
        arguments=discarded.arguments, stored_by=discarded.delegation_id, reason=reason,
    )


def _change_workflow(call, state: _CallState, delegation_id: str, number: int, name: str) -> None:
    """Set the current workflow. A change from another workflow discards the stored write and cancels older delegations."""
    previous = state.workflow
    state.workflow = name
    write_record(call, "delegation_workflow", delegation_id=delegation_id, workflow=name, previous=previous)
    if previous is None:
        return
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
    if name == SELECTION_TOOL_NAME:
        workflow = tool_call.arguments.get("workflow")
        if workflow not in workflow_set:
            return _error_result(
                tool_call, "unknown_workflow", f"The task names are: {', '.join(workflow_set.names())}."
            )
        return ToolResult(call_id=tool_call.call_id, output={"ok": True, "workflow": workflow})
    if name not in tools:
        return _error_result(
            tool_call, "unknown_tool", f"The current task has no tool named {name}. The tools are: {', '.join(tools.names())}."
        )

    tool = tools.get(name)
    arguments = tool_call.arguments
    check = None
    if tool.is_write:
        if not write_allowed:
            return _error_result(
                tool_call, "one_write_at_a_time",
                f"The server did not run {name}. The caller confirms one change at a time. Ask about the first change first.",
            )
        check = state.pending.check(name, arguments, delegation_id, read_transcript(call))
        if check.replaced is not None:
            _record_discard(call, delegation_id, check.replaced, reason="the details changed")
            _cancel_older(call, state, delegation_id, number)
        if check.action == STORE:
            write_record(call, "delegation_write", action="stored", delegation_id=delegation_id, tool=name, arguments=dict(arguments))
            return ToolResult(call_id=tool_call.call_id, output=confirmation_request(name, arguments))
        if check.action == WAIT:
            write_record(call, "delegation_write", action="waiting", delegation_id=delegation_id, tool=name, arguments=dict(arguments))
            return ToolResult(call_id=tool_call.call_id, output=waiting_result(name, arguments))
        # RUN: the write runs with the arguments that the receptionist read to the caller.
        arguments = check.write.arguments

    start = time.perf_counter()
    try:
        output = await tools.call(name, arguments)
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
) -> list[ToolResult]:
    """Run every tool call of one backend response at the same time. Return the results in the order of the calls.

    The runner checks the confirmation only for the first write call of one response.
    Each later write call of the same response gets an error result, so one stored write cannot replace another.
    """
    jobs = []
    write_seen = False
    for tool_call in tool_calls:
        is_write = tool_call.name in tools and tools.get(tool_call.name).is_write
        jobs.append(_run_tool_call(call, state, delegation_id, number, tool_call, tools, write_allowed=not (is_write and write_seen)))
        write_seen = write_seen or is_write
    return list(await asyncio.gather(*jobs))


# ---------------------------------------------------------------- one delegation


async def _answer(call, state: _CallState, delegation_id: str, number: int) -> str:
    """Run the backend model for one delegation. Return the reply text for GPT-Live."""
    transcript = await _read_transcript_after_caller_speech(call, state)
    conversation = build_conversation(transcript)
    if not conversation:
        return NO_SPEECH_TEXT
    client = _backend()

    if state.workflow not in workflow_set:
        selection_tools = ToolSet([_selection_tool()])
        result = await _request(call, delegation_id, "selection", client.respond(_selection_prompt(), conversation, selection_tools))
        name = next(
            (
                tool_call.arguments.get("workflow")
                for tool_call in result.tool_calls
                if tool_call.name == SELECTION_TOOL_NAME and tool_call.arguments.get("workflow") in workflow_set
            ),
            None,
        )
        if name is None:
            # No workflow fits the request. The reply of the selection step says so (PRD, Requests outside the workflows 3).
            return result.text
        _change_workflow(call, state, delegation_id, number, name)

    selected = workflow_set.select(state.workflow)
    tools = _workflow_tools(selected)
    result = await _request(call, delegation_id, selected.name, client.respond(_workflow_prompt(selected, state), conversation, tools))
    for _ in range(MAX_BACKEND_ROUNDS):
        if not result.tool_calls:
            return result.text
        new_workflow = _requested_workflow(result, state.workflow)
        if new_workflow is not None:
            _change_workflow(call, state, delegation_id, number, new_workflow)
            selected = workflow_set.select(new_workflow)
            tools = _workflow_tools(selected)
            request = client.respond(_workflow_prompt(selected, state), conversation, tools)
        else:
            tool_results = await run_tool_calls(call, state, delegation_id, number, result.tool_calls, tools)
            request = client.send_tool_results(result, tool_results)
        result = await _request(call, delegation_id, selected.name, request)
    write_record(call, "delegation_error", delegation_id=delegation_id, error=f"more than {MAX_BACKEND_ROUNDS} backend rounds")
    return result.text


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


async def send_result(call, delegation_id: str, text: str) -> None:
    """Send the text to GPT-Live with session.commentary.append and the delegation ID. Then record the tool delay."""
    text = text.strip() or NO_ANSWER_TEXT
    if call.sideband is None:
        log.warning("Call %s: delegation %s has a result, but the sideband is not open", call.session_id, delegation_id)
        write_record(call, "delegation_error", delegation_id=delegation_id, error="the sideband is not open")
        return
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
        write_record(call, "delegation_cancelled", delegation_id=delegation_id)
        log.info("Call %s: delegation %s cancelled", call.session_id, delegation_id)
        raise
    except Exception as error:
        # The message of a provider error can repeat part of the API key, so the log gets only the error type.
        log.error("Call %s: delegation %s failed: %s", call.session_id, delegation_id, type(error).__name__)
        write_record(call, "delegation_error", delegation_id=delegation_id, error=type(error).__name__)
        text = ERROR_TEXT
    await send_result(call, delegation_id, text)


# ---------------------------------------------------------------- listener functions


async def on_call_start(call) -> None:
    _state(call)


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
