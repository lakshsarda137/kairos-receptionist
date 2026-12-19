"""Silence listener: checks twice that a silent caller is present, then ends the call politely.

PRD, Unclear speech 3: "After a long silence, the receptionist checks twice that the caller is present.
It then ends the call politely."

A silence is a time in which nobody speaks, no backend work runs and the caller does not type. The page measures the
speech from the audio levels, because "Gaps between transcript events alone do not establish silence" (docs/api_notes.md).
The page also reports typing: a caller who types a message is present. The first silence can start only after the
receptionist has spoken, so the time before the greeting does not count.

Steps
-----
1. After LONG_SILENCE_SECONDS of silence, the listener asks GPT-Live to check that the caller is present.
2. After LONG_SILENCE_SECONDS more, the listener asks a second time.
3. After LONG_SILENCE_SECONDS more, the listener asks GPT-Live to say goodbye. The listener waits for the end of the
   goodbye and then ends the call.
Any speech, typing or typed message of the caller starts the steps again from the first step, also during the goodbye.

The invitation after an interruption
-----------------------------------
PRD, Interruptions and corrections 2: the caller speaks over the reply and then stops, because the receptionist was still
speaking. After INVITATION_SECONDS of silence, the listener tells GPT-Live to invite the caller to continue. The listener sends one
invitation for each interruption, and sends no invitation when the receptionist has answered or backend work runs.
The listener also sends no invitation in an emergency, because the caller must hang up and call 911 (scripted call 08 of 2026-12-19).

The messages of the silence steps go to GPT-Live with session.commentary.append: "Information the model should speak aloud, paraphrasing the
appended text". The steps continue when GPT-Live does not speak, so a silent call always ends.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field

from receptionist.events import AUDIO_SPEECH, call_ending
from receptionist.listeners.call_log import write_record
from receptionist.listeners.delegation import running_tasks
from receptionist.listeners.emergency import in_emergency

log = logging.getLogger(__name__)

# Two checks and the goodbye take about 55 seconds together, so the test script 11 sees the end of the call in its 60 seconds of silence.
LONG_SILENCE_SECONDS = 15.0
CHECKS = 2
# The longest wait for the start of the goodbye and for the end of the goodbye, and the time after the goodbye for a late answer.
GOODBYE_START_SECONDS = 4.0
GOODBYE_END_SECONDS = 12.0
AFTER_GOODBYE_SECONDS = 1.5
POLL_SECONDS = 0.25
# A usual answer of GPT-Live starts 1.2 to 2.5 seconds after the caller's last word (10 calls of 2026-12-19). A shorter time would interrupt an answer.
INVITATION_SECONDS = 2.5
INVITATION_INSTRUCTION = (
    "The caller spoke over your reply and is now silent. When the caller's last sentence is not finished, invite the caller to continue in a "
    "few words, such as \"Go ahead, you were saying?\". When the caller's last sentence is complete, answer the sentence."
)

CHECK_TEXTS = (
    "The caller has been silent for a while. Ask the caller in one short, friendly sentence whether the caller is still there.",
    "The caller is still silent. Ask one more time, in one short sentence, whether the caller can hear you.",
)
GOODBYE_TEXT = (
    "The caller does not answer. Say in one or two short sentences that you are ending the call now, "
    "and that the caller can call again at any time. Then say goodbye."
)
EVENT_ID_PREFIX = "silence_"
INPUT_TRANSCRIPT = "session.input_transcript.delta"
# The name of the attribute on the Call object that holds the state of the silence listener.
STATE_ATTRIBUTE = "silence_state"


@dataclass
class _State:
    receptionist_speaking: bool = False
    caller_speaking: bool = False
    receptionist_has_spoken: bool = False
    # True from an interruption of the reply until the receptionist answers or the listener sends the invitation.
    interrupted: bool = False
    # The time.monotonic() value of the last moment that was not silent.
    quiet_since: float = field(default_factory=time.monotonic)
    # The checks since the last sign of the caller.
    checks: int = 0
    # Counts the signs of the caller: speech, typing and typed messages.
    caller_signs: int = 0
    messages: int = 0
    watcher: asyncio.Task | None = None
    # The task that ends the call. The record keeps the task alive.
    ending: asyncio.Task | None = None


def _state(call) -> _State:
    state = getattr(call, STATE_ATTRIBUTE, None)
    if state is None:
        state = _State()
        setattr(call, STATE_ATTRIBUTE, state)
    return state


def _caller_is_present(call) -> None:
    state = _state(call)
    state.quiet_since = time.monotonic()
    state.checks = 0
    state.caller_signs += 1


async def _speak(call, state: _State, text: str) -> None:
    state.messages += 1
    if call.sideband is None:
        return
    try:
        await call.sideband.session.commentary.append(
            content=text, delegation_id=None, event_id=f"{EVENT_ID_PREFIX}{state.messages}"
        )
    except Exception as error:
        log.error("Call %s: sending the message after a silence failed: %s", call.session_id, type(error).__name__)


async def _invite(call, state: _State) -> None:
    """Tell GPT-Live to invite the caller to continue after an interruption."""
    state.interrupted = False
    if in_emergency(call):
        return
    state.messages += 1
    write_record(call, "silence", action="invitation")
    if call.sideband is None:
        return
    try:
        await call.sideband.session.instructions.append(
            content=INVITATION_INSTRUCTION, delegation_id=None, event_id=f"{EVENT_ID_PREFIX}{state.messages}"
        )
    except Exception as error:
        log.error("Call %s: sending the invitation failed: %s", call.session_id, type(error).__name__)


async def _wait_for(condition, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        await asyncio.sleep(POLL_SECONDS)
    return condition()


async def _say_goodbye_and_end(call, state: _State) -> None:
    """Say goodbye and end the call. A sign of the caller during the goodbye keeps the call open."""
    signs = state.caller_signs
    write_record(call, "silence", action="goodbye")
    await _speak(call, state, GOODBYE_TEXT)
    await _wait_for(lambda: state.receptionist_speaking or state.caller_signs != signs, GOODBYE_START_SECONDS)
    await _wait_for(lambda: not state.receptionist_speaking or state.caller_signs != signs, GOODBYE_END_SECONDS)
    if await _wait_for(lambda: state.caller_signs != signs, AFTER_GOODBYE_SECONDS):
        write_record(call, "silence", action="caller_returned")
        return
    log.info("Call %s: the caller did not answer. Ending the call.", call.session_id)
    write_record(call, "silence", action="ended")
    await call.send_to_page(call_ending("silence"))
    if call.end_call is not None:
        state.ending = asyncio.create_task(call.end_call(), name="end after silence")
        # on_call_end() cancels the watcher. The watcher must not start a new silence before.
        await asyncio.sleep(3600)


async def _watch(call, state: _State) -> None:
    while True:
        await asyncio.sleep(POLL_SECONDS)
        now = time.monotonic()
        if state.receptionist_speaking or state.caller_speaking or not state.receptionist_has_spoken or running_tasks(call):
            state.quiet_since = now
            if running_tasks(call):
                # The caller finished a request, and the result of the backend work is the answer.
                state.interrupted = False
            continue
        if state.interrupted and now - state.quiet_since >= INVITATION_SECONDS:
            await _invite(call, state)
            state.quiet_since = time.monotonic()
            continue
        if now - state.quiet_since < LONG_SILENCE_SECONDS:
            continue
        if state.checks < CHECKS:
            state.checks += 1
            write_record(call, "silence", action="check", number=state.checks)
            await _speak(call, state, CHECK_TEXTS[state.checks - 1])
        else:
            await _say_goodbye_and_end(call, state)
        state.quiet_since = time.monotonic()


async def on_call_start(call) -> None:
    state = _state(call)
    state.watcher = asyncio.create_task(_watch(call, state), name="silence watcher")


async def on_audio_measurement(call, measurement: dict) -> None:
    if measurement["type"] != AUDIO_SPEECH:
        return
    state = _state(call)
    starts = measurement["edge"] == "start"
    if measurement["source"] == "receptionist":
        state.receptionist_speaking = starts
        state.receptionist_has_spoken = True
        if starts and not state.caller_speaking:
            # The receptionist answers. Speech that starts during caller speech is the rest of the interrupted reply.
            state.interrupted = False
        state.quiet_since = time.monotonic()
        return
    if starts and state.receptionist_speaking:
        state.interrupted = True
    state.caller_speaking = starts
    _caller_is_present(call)


async def on_session_event(call, event: dict) -> None:
    # The words of the caller, also typed words. A transcript event can come when the speech was too quiet for the page.
    if event.get("type") == INPUT_TRANSCRIPT and any(letter.isalnum() for letter in event.get("delta") or ""):
        _caller_is_present(call)


async def on_caller_typing(call) -> None:
    _caller_is_present(call)


async def on_call_end(call) -> None:
    watcher = _state(call).watcher
    if watcher is not None:
        watcher.cancel()
