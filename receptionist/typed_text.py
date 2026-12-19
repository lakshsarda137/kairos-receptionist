"""Typed text of the caller: the caller types a message on the page in place of speech.

The page sends one caller.text message for each typed message (receptionist/events.py). receive() does two things:
1. receive() gives every listener a session.input_transcript.delta event with the typed text. GPT-Live sends the
   same event type for caller speech. The transcript, the backend request, the check of the caller's yes and
   the call log therefore use typed text in the same way as speech. The field "typed" marks the event in the call log.
2. receive() sends the typed text to GPT-Live with session.thinking.append. GPT-Live answers with speech.

Source: the OpenAI Delegation guide, "Accept typed input"
(https://developers.openai.com/api/docs/guides/live-delegation): "Callers can switch between speaking and
typing in the same session." "For a conversational reply, send the message to GPT-Live." The example of the guide is a
session.thinking.append message with the content: The caller typed "I'm not feeling great". Reply aloud now.

The page also sends audio.speech messages for the start and the end of the caller's turn with each typed
message. The interruption listener and the delay listener need no code for typed text.
"""

import asyncio
import json
import logging

from receptionist.events import call_listeners

log = logging.getLogger(__name__)

EVENT_ID_PREFIX = "typed_"
CONTENT = "The caller typed {text}. Treat the typed words as the caller's speech. Reply aloud now."
# The longest wait for the sideband connection. The page accepts typed text only after the start of the session.
SIDEBAND_WAIT_SECONDS = 3.0
# The name of the attribute on the Call object that holds the number of typed messages.
COUNT_ATTRIBUTE = "typed_text_count"


async def receive(call, message: dict) -> None:
    """Pass one checked caller.text message to every listener, then to GPT-Live."""
    number = getattr(call, COUNT_ATTRIBUTE, 0) + 1
    setattr(call, COUNT_ATTRIBUTE, number)
    event_id = f"{EVENT_ID_PREFIX}{number}"
    # The session time of the message: milliseconds from the creation of the session.
    session_ms = max(0, round(message["time_ms"] - call.created_at_ms))
    # The listeners get the text first. GPT-Live can send a delegation right after the text, and the
    # delegation runner then reads the transcript. The space separates the text from earlier caller text.
    await call_listeners(call.listeners, "on_session_event", call, {
        "type": "session.input_transcript.delta", "event_id": event_id, "delta": f" {message['text']}",
        "start_ms": session_ms, "end_ms": session_ms, "typed": True,
    })
    await _send_to_gpt_live(call, message["text"], event_id)


async def _send_to_gpt_live(call, text: str, event_id: str) -> None:
    try:
        await asyncio.wait_for(call.sideband_ready.wait(), timeout=SIDEBAND_WAIT_SECONDS)
    except asyncio.TimeoutError:
        pass
    if call.sideband is None:
        log.warning("Call %s: %s was not sent to GPT-Live, because the sideband is not open", call.session_id, event_id)
        return
    try:
        # json.dumps() adds the quotation marks and escapes each quotation mark inside the text.
        await call.sideband.session.thinking.append(
            content=CONTENT.format(text=json.dumps(text, ensure_ascii=False)), delegation_id=None, event_id=event_id
        )
    except Exception as error:
        log.error("Call %s: sending %s to GPT-Live failed: %s", call.session_id, event_id, type(error).__name__)
        return
    log.info("Call %s: sent %s to GPT-Live", call.session_id, event_id)
