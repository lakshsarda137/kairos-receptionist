"""Reading of one saved call log for the replay.

receptionist/listeners/call_log.py writes the call log: one JSON object on each line, with
"server_time_ms" and "record". The replay divides the records into two groups.

Inputs: the records that GPT-Live and the browser page caused.
    "session_event"       one event from GPT-Live
    "audio_measurement"   one audio measurement from the page
The replay sends the inputs to the listeners again, in the saved order.

Expected results: the records that the server wrote about the delegations.
    "delegation_start"     the delegation ID and the workflow of the call at the start
    "delegation_backend"   the tool names of one response of the backend model
    "delegation_workflow"  the workflow that a choose_workflow call selected
    "delegation_write"     the arguments of a write tool call
    "delegation_tool"      one tool run: the tool name and the run time in milliseconds
    "tool_delay"           the tool delay of one delegation
    "delegation_result"    the tool delay of one delegation, in older logs
The reader ignores every other record type, so a new record type in a log changes nothing here.

The arguments of a tool call
----------------------------
A "delegation_backend" record lists the tool names in "tool_calls". The reader finds the
arguments in four places, in this order:
1. The "tool_arguments" field: one argument dict for each name in "tool_calls", in the same order.
   The delegation runner writes the field from 14 December 2026. Older logs have no such field.
2. An entry of "tool_calls" that is a JSON object {"name": ..., "arguments": {...}}.
3. For choose_workflow: the workflow of the next "delegation_workflow" record, or the
   workflow of the call when no "delegation_workflow" record follows.
4. For a write tool: the arguments of the next "delegation_write" record for the same tool.
For every other tool call the log has no arguments. The replay then calls the tool with no
arguments and lists the tool in the report.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

# The name of the workflow selection tool in logs from before 19 December 2026. The server no longer has the tool.
SELECTION_TOOL = "choose_workflow"

INPUT_RECORDS = ("session_event", "audio_measurement")


class SavedCallError(ValueError):
    """The file is not a call log that the replay can read."""


@dataclass
class RecordedToolCall:
    """One tool call in one response of the backend model. arguments is None when the log has no arguments."""

    name: str
    arguments: dict[str, Any] | None = None


@dataclass
class RecordedResponse:
    """One response of the backend model, from one "delegation_backend" record.

    server_time_ms is the server time of the record: the time when the saved call got the response.
    """

    step: str
    tool_calls: list[RecordedToolCall]
    server_time_ms: float | None = None


@dataclass
class ToolRun:
    """One run of a tool function and the run time in milliseconds."""

    name: str
    duration_ms: float | None


@dataclass
class RecordedDelegation:
    """The saved results of one delegation."""

    delegation_id: str
    responses: list[RecordedResponse] = field(default_factory=list)
    tool_runs: list[ToolRun] = field(default_factory=list)
    tool_delay_ms: float | None = None
    # The workflow of the call at the start of the delegation, and after each workflow change.
    workflow: str | None = None
    # choose_workflow calls and write calls of the latest response that still have no arguments.
    _open_calls: list[RecordedToolCall] = field(default_factory=list, repr=False)


@dataclass
class Input:
    """One record that the replay sends to the listeners: a session event or an audio measurement."""

    server_time_ms: float
    record: str
    payload: dict[str, Any]


@dataclass
class SavedCall:
    path: Path
    session_id: str
    start_ms: float
    inputs: list[Input]
    delegations: dict[str, RecordedDelegation]
    # The sector of the call. A call log from before the setting SECTOR has no sector. Those calls used the dental data.
    sector: str = "dental"


def _read_lines(path: Path) -> list[dict]:
    records = []
    with open(path, encoding="utf-8") as file:
        for number, line in enumerate(file, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError as error:
                raise SavedCallError(f"{path}, line {number}: the line is not JSON.") from error
            if not isinstance(record, dict) or "record" not in record or "server_time_ms" not in record:
                raise SavedCallError(f"{path}, line {number}: the line has no 'record' or no 'server_time_ms' field.")
            records.append(record)
    return records


def _tool_call(entry: Any) -> RecordedToolCall:
    if isinstance(entry, dict):
        arguments = entry.get("arguments")
        return RecordedToolCall(name=str(entry.get("name")), arguments=dict(arguments) if isinstance(arguments, dict) else None)
    return RecordedToolCall(name=str(entry))


def _close_open_calls(delegation: RecordedDelegation) -> None:
    """Give each open choose_workflow call the current workflow. A write call without a "delegation_write" record keeps no arguments."""
    for tool_call in delegation._open_calls:
        if tool_call.name == SELECTION_TOOL and tool_call.arguments is None and delegation.workflow is not None:
            tool_call.arguments = {"workflow": delegation.workflow}
    delegation._open_calls = []


def without_selection(delegations: dict[str, RecordedDelegation]) -> dict[str, RecordedDelegation]:
    """Return the delegations without the choose_workflow calls. The server code has no tool choose_workflow now.

    A saved response that only called choose_workflow is left out, because the server no longer sends the request.
    """
    result = {}
    for delegation_id, delegation in delegations.items():
        responses = []
        for response in delegation.responses:
            kept = [tool_call for tool_call in response.tool_calls if tool_call.name != SELECTION_TOOL]
            if kept or not response.tool_calls:
                responses.append(replace(response, tool_calls=kept))
        result[delegation_id] = replace(delegation, responses=responses)
    return result


def read_saved_call(path: str | Path) -> SavedCall:
    """Read one call log. Return the inputs and the saved results of each delegation."""
    path = Path(path)
    records = _read_lines(path)
    if not records:
        raise SavedCallError(f"{path} is empty.")

    session_id = path.stem
    start_ms = float(records[0]["server_time_ms"])
    inputs: list[Input] = []
    delegations: dict[str, RecordedDelegation] = {}
    call_workflow: str | None = None
    sector = "dental"

    def delegation_of(record: dict) -> RecordedDelegation | None:
        delegation_id = record.get("delegation_id")
        if not isinstance(delegation_id, str):
            return None
        if delegation_id not in delegations:
            delegations[delegation_id] = RecordedDelegation(delegation_id=delegation_id, workflow=call_workflow)
        return delegations[delegation_id]

    for record in records:
        kind = record["record"]
        if kind == "call_start":
            session_id = str(record.get("session_id") or session_id)
            start_ms = float(record["server_time_ms"])
            if isinstance(record.get("sector"), str) and record["sector"]:
                sector = record["sector"]
        elif kind in INPUT_RECORDS:
            payload = record.get("event") if kind == "session_event" else record.get("measurement")
            if isinstance(payload, dict):
                inputs.append(Input(server_time_ms=float(record["server_time_ms"]), record=kind, payload=payload))
                if payload.get("type") == "session.delegation.created":
                    delegation_id = (payload.get("delegation") or {}).get("id")
                    if isinstance(delegation_id, str):
                        delegation_of({"delegation_id": delegation_id})
        elif kind == "delegation_start":
            delegation = delegation_of(record)
            if delegation is not None:
                delegation.workflow = record.get("workflow") or call_workflow
        elif kind == "delegation_backend":
            delegation = delegation_of(record)
            if delegation is None:
                continue
            _close_open_calls(delegation)
            tool_calls = [_tool_call(entry) for entry in record.get("tool_calls") or []]
            saved_arguments = record.get("tool_arguments")
            if isinstance(saved_arguments, list) and len(saved_arguments) == len(tool_calls):
                for tool_call, arguments in zip(tool_calls, saved_arguments):
                    if tool_call.arguments is None and isinstance(arguments, dict):
                        tool_call.arguments = dict(arguments)
            delegation.responses.append(
                RecordedResponse(step=str(record.get("step")), tool_calls=tool_calls, server_time_ms=float(record["server_time_ms"]))
            )
            delegation._open_calls = [tool_call for tool_call in tool_calls if tool_call.arguments is None]
        elif kind == "delegation_workflow":
            delegation = delegation_of(record)
            if delegation is None:
                continue
            workflow = record.get("workflow")
            chooser = next((c for c in delegation._open_calls if c.name == SELECTION_TOOL and c.arguments is None), None)
            if chooser is not None:
                chooser.arguments = {"workflow": workflow}
                delegation._open_calls.remove(chooser)
            delegation.workflow = workflow
            call_workflow = workflow
        elif kind == "delegation_write":
            delegation = delegation_of(record)
            if delegation is None or not isinstance(record.get("arguments"), dict):
                continue
            writer = next((c for c in delegation._open_calls if c.name == record.get("tool") and c.arguments is None), None)
            if writer is not None:
                writer.arguments = dict(record["arguments"])
                delegation._open_calls.remove(writer)
        elif kind == "delegation_tool":
            delegation = delegation_of(record)
            if delegation is not None:
                duration = record.get("duration_ms")
                delegation.tool_runs.append(
                    ToolRun(name=str(record.get("tool")), duration_ms=float(duration) if isinstance(duration, (int, float)) else None)
                )
        elif kind in ("tool_delay", "delegation_result"):
            delegation = delegation_of(record)
            value = record.get("tool_delay_ms")
            if delegation is not None and delegation.tool_delay_ms is None and isinstance(value, (int, float)):
                delegation.tool_delay_ms = float(value)

    for delegation in delegations.values():
        _close_open_calls(delegation)
    if not inputs:
        raise SavedCallError(f"{path} has no session event and no audio measurement.")
    return SavedCall(
        path=path, session_id=session_id, start_ms=start_ms, inputs=inputs, delegations=delegations, sector=sector
    )
