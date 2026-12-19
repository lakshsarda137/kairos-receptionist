"""Typed text of the caller: the caller types a message on the page, and GPT-Live hears the message as speech.

The page sends one caller.text message for each typed message (receptionist/events.py). receive() does three things:
1. receive() makes speech from the text on this computer (receptionist/speech.py).
2. receive() gives every listener a session.input_transcript.delta event with the typed text. GPT-Live sends the
   same event type for caller speech. The transcript, the backend request, the check of the caller's yes and
   the call log therefore use typed text in the same way as speech. The field "typed" marks the event in the call log.
3. receive() sends the speech to the page. The page puts the speech into the call in place of the microphone.
   The page measures the start and the end of the speech in the same way as for the microphone, so each delay
   of a typed turn starts at the end of the speech.

GPT-Live gets no sign that the caller typed. Before 19 December 2026, the server sent typed text with
session.thinking.append. In the call of 2026-12-19 12:13, GPT-Live did not react to such a message.

GPT-Live also writes a transcript of the speech, and can mishear a name. is_heard_typed_speech() finds these transcript events.
The sideband code writes the events to the call log and does not pass the events to the listeners, so the
transcript has the exact typed text and has the text once.
"""

import asyncio
import logging
import time

from receptionist import speech
from receptionist.events import call_listeners, caller_speech, caller_speech_failed
from receptionist.listeners.call_log import write_record

log = logging.getLogger(__name__)

EVENT_ID_PREFIX = "typed_"
INPUT_TRANSCRIPT = "session.input_transcript.delta"
# The last transcript event of a sentence came at most about 1 second after the end of the speech in the calls of 15 December 2026.
HEARD_TAIL_SECONDS = 2.0
# The name of the attribute on the Call object that holds the state of the typed text.
STATE_ATTRIBUTE = "typed_text_state"


class _State:
    def __init__(self) -> None:
        self.count = 0
        self.language = speech.ENGLISH
        # The time.monotonic() value at which the page has played all speech.
        self.speech_ends_at = 0.0


def _state(call) -> _State:
    state = getattr(call, STATE_ATTRIBUTE, None)
    if state is None:
        state = _State()
        setattr(call, STATE_ATTRIBUTE, state)
    return state


async def receive(call, message: dict) -> None:
    """Make speech from one checked caller.text message. Pass the text to every listener and the speech to the page."""
    state = _state(call)
    state.count += 1
    event_id = f"{EVENT_ID_PREFIX}{state.count}"
    state.language = speech.language_of(message["text"], state.language)
    started = time.monotonic()
    try:
        wav, seconds = await asyncio.to_thread(speech.make_speech, message["text"], state.language)
    except Exception as error:
        log.error("Call %s: making the speech of %s failed: %s", call.session_id, event_id, type(error).__name__)
        await call.send_to_page(caller_speech_failed())
        return
    # The listeners get the text before GPT-Live hears the speech. GPT-Live can send a delegation right after the speech,
    # and the delegation runner then reads the transcript. The space separates the text from earlier caller text.
    session_ms = max(0, round(time.time() * 1000.0 - call.created_at_ms))
    await call_listeners(call.listeners, "on_session_event", call, {
        "type": INPUT_TRANSCRIPT, "event_id": event_id, "delta": f" {message['text']}",
        "start_ms": session_ms, "end_ms": session_ms + round(seconds * 1000), "typed": True,
    })
    state.speech_ends_at = max(time.monotonic(), state.speech_ends_at) + seconds
    await call.send_to_page(caller_speech(wav))
    write_record(
        call, "typed_speech", event_id=event_id, language=state.language,
        made_in_ms=round((time.monotonic() - started) * 1000.0, 1), speech_ms=round(seconds * 1000),
    )


def is_heard_typed_speech(call, event: dict) -> bool:
    """Return True for a transcript event of GPT-Live about speech that the server made. Write the event to the call log."""
    if event.get("type") != INPUT_TRANSCRIPT or time.monotonic() > _state(call).speech_ends_at + HEARD_TAIL_SECONDS:
        return False
    write_record(call, "typed_speech_heard", delta=event.get("delta"), start_ms=event.get("start_ms"), end_ms=event.get("end_ms"))
    return True
