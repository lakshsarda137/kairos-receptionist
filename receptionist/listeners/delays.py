"""Delay listener: computes the reply delay and the tool delay of each turn.

PRD, Latency requirements. One turn is one period of caller speech followed by one
period of receptionist speech. The listener starts a new turn when the caller starts to
speak after the receptionist has spoken in the current turn. A pause in the caller's
speech before any reply keeps the current turn.

Reply delay: the time from the end of the caller's speech to the first reply audio. No
session event marks the end of the caller's speech (docs/api_notes.md). The browser page
reports both times in audio.speech messages (receptionist/events.py). The reply delay is
the time_ms of the first receptionist "start" minus the time_ms of the last caller "end"
before the start. When the reply starts while the caller is still speaking, the turn has
no reply delay.

Tool delay: the time from a delegation event to the result that the server sends. The
listener stores the server time of each session.delegation.created event. The
Delegation runner calls tool_result_sent(call, delegation_id) right after the runner
sends the result with session.commentary.append. The confirmation event
session.commentary.appended cannot replace this call: in the OpenAI package the event
has only event_id, client_event_id, start_ms and end_ms, and no delegation ID. The tool
delay of a turn is the longest tool delay of the delegations in the turn.

Time to answer: the time from the end of the caller's speech to the start of the answer.
For a turn without a delegation, the time to answer equals the reply delay. For a turn with
delegations, the answer is the first receptionist speech that starts after the server sent the
result of every delegation of the turn. The reply delay of such a turn often measures only a
spoken acknowledgment, such as "Let me check". When the receptionist speaks without a pause
from the acknowledgment into the answer, the page reports no new speech start, and the turn
has no time to answer.

The listener writes each delay to the call log and sends each turn to the page with
events.turn_delay(...). The listener sends a turn at the first of these moments:
- The first reply audio of the turn ends, the reply delay is known and the turn has no delegation.
  The listener waits for the end of the reply audio, because GPT-Live can send a delegation
  event after the reply audio starts.
- The reply delay and the tool delay of every delegation of the turn are known.
- The turn ends. A turn ends when the next turn starts, at session.closed, or at the end of the call.
The page can close the page socket before session.closed. The listener therefore sends a turn
without a tool at the end of the reply audio, and does not wait for the end of the turn. When a later delegation or tool result
changes the delays of a turn that the page already has, the listener sends the turn again.
The page replaces the row of a turn with the later message.

The state of each call is stored on the Call object, not in this module.
load_listeners() creates a new module object each time, so the Delegation runner can
hold a different module object. tool_result_sent() works with any module object.
"""

import logging
import time
from dataclasses import dataclass, field

from receptionist import events
from receptionist.listeners.call_log import write_record

log = logging.getLogger(__name__)

# The name of the attribute on the Call object that holds the state of this listener.
STATE_ATTRIBUTE = "delay_state"


def _now_ms() -> float:
    """The server clock, in milliseconds since 1 January 1970. Tests replace this function."""
    return time.time() * 1000.0


@dataclass
class _Turn:
    number: int
    last_caller_end_ms: float | None = None
    receptionist_spoke: bool = False
    reply_measured: bool = False
    reply_delay_ms: float | None = None
    delegation_ids: list[str] = field(default_factory=list)
    # The time to answer of a turn with delegations. A turn without a delegation uses the reply delay.
    answer_ms: float | None = None
    # The reply delay, the tool delay and the time to answer in the last message to the page.
    # None before the first message.
    sent_delays: tuple[float | None, float | None, float | None] | None = None

    @property
    def sent(self) -> bool:
        return self.sent_delays is not None


@dataclass
class _Delegation:
    turn: _Turn | None
    created_ms: float
    tool_delay_ms: float | None = None
    # The server time when the server sent the result.
    result_ms: float | None = None


@dataclass
class _CallState:
    turns: list[_Turn] = field(default_factory=list)
    current: _Turn | None = None
    caller_speaking: bool = False
    receptionist_speaking: bool = False
    delegations: dict[str, _Delegation] = field(default_factory=dict)
    # Delegations that arrive before the first caller speech. The first turn gets them.
    waiting_delegations: list[str] = field(default_factory=list)


def _state(call) -> _CallState:
    state = getattr(call, STATE_ATTRIBUTE, None)
    if state is None:
        state = _CallState()
        setattr(call, STATE_ATTRIBUTE, state)
    return state


def _tool_delay(state: _CallState, turn: _Turn) -> float | None:
    values = [state.delegations[i].tool_delay_ms for i in turn.delegation_ids]
    values = [value for value in values if value is not None]
    return max(values) if values else None


def _answer(turn: _Turn) -> float | None:
    return turn.answer_ms if turn.delegation_ids else turn.reply_delay_ms


def turn_delays(call) -> list[dict]:
    """Return the reply delay, the tool delay and the time to answer of each turn of the call, in turn order."""
    state = _state(call)
    return [
        {"turn": turn.number, "reply_delay_ms": turn.reply_delay_ms, "tool_delay_ms": _tool_delay(state, turn),
         "answer_ms": _answer(turn)}
        for turn in state.turns
    ]


async def _send(call, state: _CallState, turn: _Turn) -> None:
    """Send the delays of the turn to the page, unless the page already has the same delays."""
    tool_delay_ms = _tool_delay(state, turn)
    answer_ms = _answer(turn)
    if turn.sent_delays == (turn.reply_delay_ms, tool_delay_ms, answer_ms):
        return
    turn.sent_delays = (turn.reply_delay_ms, tool_delay_ms, answer_ms)
    write_record(
        call, "turn_delay", turn=turn.number, reply_delay_ms=turn.reply_delay_ms, tool_delay_ms=tool_delay_ms,
        answer_ms=answer_ms,
    )
    message = events.turn_delay(
        turn=turn.number, reply_delay_ms=turn.reply_delay_ms, tool_delay_ms=tool_delay_ms, answer_ms=answer_ms
    )
    try:
        await call.send_to_page(message)
    except Exception as error:
        log.error("Call %s: sending the delays of turn %d to the page failed: %s", call.session_id, turn.number, type(error).__name__)


async def _send_if_known(call, state: _CallState, turn: _Turn, reply_ended: bool = False) -> None:
    """Send the turn when the reply delay is known and every delegation of the turn has a tool delay.

    A turn without a delegation is sent only when reply_ended is True. A turn that the page
    already has is sent again when the delays changed.
    """
    if not turn.sent:
        if turn.reply_delay_ms is None:
            return
        if not turn.delegation_ids and not reply_ended:
            return
    if all(state.delegations[i].tool_delay_ms is not None for i in turn.delegation_ids):
        await _send(call, state, turn)


async def _end_turn(call, state: _CallState, turn: _Turn | None) -> None:
    if turn is not None:
        await _send(call, state, turn)


async def _start_turn(call, state: _CallState) -> _Turn:
    await _end_turn(call, state, state.current)
    turn = _Turn(number=len(state.turns) + 1)
    state.turns.append(turn)
    state.current = turn
    for delegation_id in state.waiting_delegations:
        state.delegations[delegation_id].turn = turn
        turn.delegation_ids.append(delegation_id)
    state.waiting_delegations.clear()
    return turn


async def _caller_edge(call, state: _CallState, edge: str, time_ms: float) -> None:
    if edge == "start":
        if state.caller_speaking:
            return
        state.caller_speaking = True
        if state.current is None or state.current.receptionist_spoke:
            await _start_turn(call, state)
        return
    state.caller_speaking = False
    turn = state.current if state.current is not None else await _start_turn(call, state)
    turn.last_caller_end_ms = time_ms


async def _receptionist_edge(call, state: _CallState, edge: str, time_ms: float) -> None:
    if edge == "end":
        state.receptionist_speaking = False
        turn = state.current
        if turn is not None and turn.receptionist_spoke:
            await _send_if_known(call, state, turn, reply_ended=True)
        return
    if state.receptionist_speaking:
        return
    state.receptionist_speaking = True
    turn = state.current
    if turn is None:
        # The greeting comes before any caller speech. The greeting is not part of a turn.
        return
    turn.receptionist_spoke = True
    answered = _record_answer(call, state, turn, time_ms)
    if turn.reply_measured:
        if answered and turn.sent:
            await _send(call, state, turn)
        return
    turn.reply_measured = True
    if state.caller_speaking or turn.last_caller_end_ms is None:
        write_record(call, "reply_delay", turn=turn.number, reply_delay_ms=None, note="the reply started during caller speech")
        return
    turn.reply_delay_ms = round(time_ms - turn.last_caller_end_ms, 1)
    write_record(
        call, "reply_delay", turn=turn.number, reply_delay_ms=turn.reply_delay_ms,
        caller_end_ms=turn.last_caller_end_ms, reply_start_ms=time_ms,
    )
    await _send_if_known(call, state, turn)


def _record_answer(call, state: _CallState, turn: _Turn, time_ms: float) -> bool:
    """Store the time to answer when receptionist speech starts after the result of every delegation of the turn.

    Return True when the function stored a time to answer.
    """
    if not turn.delegation_ids or turn.answer_ms is not None or turn.last_caller_end_ms is None:
        return False
    results = [state.delegations[i].result_ms for i in turn.delegation_ids]
    if any(result is None for result in results) or time_ms < max(results):
        return False
    turn.answer_ms = round(time_ms - turn.last_caller_end_ms, 1)
    write_record(call, "answer_time", turn=turn.number, answer_ms=turn.answer_ms, answer_start_ms=time_ms)
    return True


async def tool_result_sent(call, delegation_id: str) -> float | None:
    """Record that the server sent the result of a delegation. Return the tool delay in milliseconds.

    The Delegation runner calls this function right after the runner sends the result
    with session.commentary.append. Only the first call for one delegation counts.
    Return None when the listener has no session.delegation.created event with this ID.
    """
    now = _now_ms()
    state = _state(call)
    delegation = state.delegations.get(delegation_id)
    if delegation is None:
        log.warning("Call %s: a result for delegation %s, but no delegation event has this ID", call.session_id, delegation_id)
        return None
    if delegation.tool_delay_ms is not None:
        return delegation.tool_delay_ms
    delegation.tool_delay_ms = round(now - delegation.created_ms, 1)
    delegation.result_ms = now
    turn = delegation.turn
    write_record(
        call, "tool_delay", turn=turn.number if turn else None, delegation_id=delegation_id,
        tool_delay_ms=delegation.tool_delay_ms, after_turn_sent=bool(turn and turn.sent),
    )
    if turn is not None:
        await _send_if_known(call, state, turn)
    return delegation.tool_delay_ms


async def on_call_start(call) -> None:
    _state(call)


async def on_audio_measurement(call, measurement: dict) -> None:
    # audio.level messages arrive every 100 milliseconds. Only the speech start and end messages matter here.
    if measurement["type"] != events.AUDIO_SPEECH:
        return
    state = _state(call)
    if measurement["source"] == "caller":
        await _caller_edge(call, state, measurement["edge"], measurement["time_ms"])
    else:
        await _receptionist_edge(call, state, measurement["edge"], measurement["time_ms"])


async def on_session_event(call, event: dict) -> None:
    kind = event.get("type")
    state = _state(call)
    if kind == "session.delegation.created":
        delegation_id = (event.get("delegation") or {}).get("id")
        if not delegation_id or delegation_id in state.delegations:
            return
        turn = state.current
        state.delegations[delegation_id] = _Delegation(turn=turn, created_ms=_now_ms())
        if turn is None:
            state.waiting_delegations.append(delegation_id)
        else:
            turn.delegation_ids.append(delegation_id)
    elif kind == "session.closed":
        await _end_turn(call, state, state.current)


async def on_call_end(call) -> None:
    state = _state(call)
    await _end_turn(call, state, state.current)
