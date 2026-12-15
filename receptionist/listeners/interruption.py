"""Interruption listener: tells GPT-Live to stop speaking when the caller speaks over a reply.

PRD, Interruptions and corrections 1, third mechanism. The browser page reports the start
and the end of each period of speech (audio.speech messages, receptionist/events.py).
An interruption is one start of caller speech while the receptionist is speaking.
For each interruption, this listener sends GPT-Live one session.instructions.append
message over the sideband WebSocket.

The page already mutes the reply audio during an interruption. The instruction asks
GPT-Live to stop producing more reply audio. docs/api_notes.md, question 2, quotes the
OpenAI documentation: "An appended instruction can interrupt the model's current speech
or behavior."
"""

import logging
from dataclasses import dataclass

from receptionist.events import AUDIO_SPEECH

log = logging.getLogger(__name__)

INSTRUCTION = "The caller is speaking over your reply. Stop speaking now and listen until the caller finishes. Then answer the caller's new words and each earlier caller question that you have not answered yet. Delegate to the backend each question that needs an office fact or an open appointment time."
EVENT_ID_PREFIX = "interruption_"


@dataclass
class _CallState:
    receptionist_speaking: bool = False
    caller_speaking: bool = False
    interruptions: int = 0


# The state of each active call, by session ID.
_calls: dict[str, _CallState] = {}


def reset() -> None:
    """Forget every call. The tests call reset() between tests."""
    _calls.clear()


def active_call_count() -> int:
    return len(_calls)


def _state(call) -> _CallState:
    return _calls.setdefault(call.session_id, _CallState())


async def on_call_start(call) -> None:
    _calls[call.session_id] = _CallState()


async def on_call_end(call) -> None:
    _calls.pop(call.session_id, None)


async def on_audio_measurement(call, measurement: dict) -> None:
    # audio.level messages arrive every 100 milliseconds. Only speech start and end messages matter here,
    # so the listener sends at most one instruction for each start of caller speech.
    if measurement["type"] != AUDIO_SPEECH:
        return
    state = _state(call)
    starts = measurement["edge"] == "start"

    if measurement["source"] == "receptionist":
        state.receptionist_speaking = starts
        return

    caller_was_speaking = state.caller_speaking
    state.caller_speaking = starts
    if starts and not caller_was_speaking and state.receptionist_speaking:
        state.interruptions += 1
        await _send_instruction(call, state.interruptions)


async def _send_instruction(call, number: int) -> None:
    if call.sideband is None:
        log.warning("Call %s: interruption %d, but the sideband is not open. No instruction sent.", call.session_id, number)
        return
    event_id = f"{EVENT_ID_PREFIX}{number}"
    try:
        # delegation_id is None because the instruction is about the whole conversation,
        # not about one delegated task. The OpenAI package requires the argument.
        await call.sideband.session.instructions.append(content=INSTRUCTION, delegation_id=None, event_id=event_id)
    except Exception as error:
        log.error("Call %s: interruption %d, sending the instruction failed: %s", call.session_id, number, type(error).__name__)
        return
    log.info("Call %s: interruption %d, sent \"%s\"", call.session_id, number, INSTRUCTION)


async def on_session_event(call, event: dict) -> None:
    """Write GPT-Live's confirmation of an interruption instruction to the log."""
    if event.get("type") != "session.instructions.appended":
        return
    client_event_id = event.get("client_event_id") or ""
    if client_event_id.startswith(EVENT_ID_PREFIX):
        log.info("Call %s: GPT-Live confirmed the instruction %s", call.session_id, client_event_id)
