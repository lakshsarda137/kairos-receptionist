"""Message formats between the browser page and the server, and the calls to listeners.

The page sends two kinds of audio measurement to the server:

    {"type": "audio.level", "time_ms": 1734100000123.4, "mic_level": 0.42, "reply_level": 0.0}
        The microphone level and the reply audio level, each from 0 to 1.
        The page sends one audio.level message about every 100 milliseconds.

    {"type": "audio.speech", "time_ms": 1734100000456.7, "source": "caller", "edge": "end"}
        The start or the end of one period of speech. "source" is "caller" or "receptionist".
        "edge" is "start" or "end".

The page sends one message for each text that the caller types:

    {"type": "caller.text", "time_ms": 1734100000789.0, "text": "I need a cleaning"}
        receptionist/typed_text.py passes the text to the listeners and makes speech from the text.

The page sends one message about every second while the caller types a message:

    {"type": "caller.typing"}
        The caller is present. receptionist/listeners/silence.py does not count the time as silence.

"time_ms" is milliseconds since 1 January 1970, from the clock of the page computer.
The page and the server run on the same computer, so the two clocks agree.

The server sends four kinds of messages to the page:

    {"type": "turn.delay", "turn": 3, "reply_delay_ms": 640.0, "tool_delay_ms": null, "answer_ms": 640.0}
        The reply delay and the tool delay of one turn. A delay is null when the turn has no
        such delay, for example a turn that needs no tool.

    {"type": "caller.speech", "wav": "UklGR..."}
        The speech of one typed message: a WAV file in base64 text. The page puts the speech into the call.

    {"type": "caller.speech_failed"}
        The server could not make speech from a typed message.

    {"type": "call.ending", "reason": "silence"}
        The server ends the call, because the caller did not answer.
"""

import base64
import inspect
import json
import logging
import math
from types import ModuleType
from typing import Any, Iterable

log = logging.getLogger(__name__)

AUDIO_LEVEL = "audio.level"
AUDIO_SPEECH = "audio.speech"
CALLER_TEXT = "caller.text"
CALLER_TYPING = "caller.typing"
CALL_ENDING = "call.ending"
TURN_DELAY = "turn.delay"
CALLER_SPEECH = "caller.speech"
CALLER_SPEECH_FAILED = "caller.speech_failed"

SPEECH_SOURCES = ("caller", "receptionist")
SPEECH_EDGES = ("start", "end")
# The text box of the page has the same limit (maxlength in web/index.html). 500 characters are about 35 seconds of speech.
MAX_CALLER_TEXT_CHARACTERS = 500

# The functions that a listener module may define. Each function is optional.
#   on_call_start(call)                  after the session is created
#   on_session_event(call, event)        for each event from the sideband WebSocket (a dict)
#   on_audio_measurement(call, message)  for each audio measurement from the page (a dict)
#   on_caller_typing(call)               about every second while the caller types a message on the page
#   on_call_end(call)                    once, after the call ends
# A function may be a plain function or an async function.
LISTENER_FUNCTIONS = ("on_call_start", "on_session_event", "on_audio_measurement", "on_caller_typing", "on_call_end")


class PageMessageError(ValueError):
    """A message from the page does not match a known format."""


def audio_level(*, time_ms: float, mic_level: float, reply_level: float) -> dict:
    return {"type": AUDIO_LEVEL, "time_ms": float(time_ms), "mic_level": float(mic_level), "reply_level": float(reply_level)}


def speech_edge(*, time_ms: float, source: str, edge: str) -> dict:
    return {"type": AUDIO_SPEECH, "time_ms": float(time_ms), "source": source, "edge": edge}


def turn_delay(*, turn: int, reply_delay_ms: float | None, tool_delay_ms: float | None, answer_ms: float | None = None) -> dict:
    return {
        "type": TURN_DELAY, "turn": int(turn), "reply_delay_ms": reply_delay_ms, "tool_delay_ms": tool_delay_ms,
        "answer_ms": answer_ms,
    }


def caller_speech(wav: bytes) -> dict:
    return {"type": CALLER_SPEECH, "wav": base64.b64encode(wav).decode("ascii")}


def caller_speech_failed() -> dict:
    return {"type": CALLER_SPEECH_FAILED}


def call_ending(reason: str) -> dict:
    return {"type": CALL_ENDING, "reason": reason}


def _number(message: dict, key: str, low: float | None = None, high: float | None = None) -> float:
    value = message.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise PageMessageError(f"'{key}' must be a number")
    if (low is not None and value < low) or (high is not None and value > high):
        raise PageMessageError(f"'{key}' must be from {low} to {high}")
    return float(value)


def parse_page_message(text: str) -> dict:
    """Check one message from the page. Return the message as a dict with only the known keys."""
    try:
        message = json.loads(text)
    except (TypeError, ValueError) as error:
        raise PageMessageError("the message is not JSON") from error
    if not isinstance(message, dict):
        raise PageMessageError("the message is not a JSON object")

    kind = message.get("type")
    if kind == AUDIO_LEVEL:
        return audio_level(
            time_ms=_number(message, "time_ms"),
            mic_level=_number(message, "mic_level", 0.0, 1.0),
            reply_level=_number(message, "reply_level", 0.0, 1.0),
        )
    if kind == AUDIO_SPEECH:
        if message.get("source") not in SPEECH_SOURCES:
            raise PageMessageError(f"'source' must be one of {SPEECH_SOURCES}")
        if message.get("edge") not in SPEECH_EDGES:
            raise PageMessageError(f"'edge' must be one of {SPEECH_EDGES}")
        return speech_edge(time_ms=_number(message, "time_ms"), source=message["source"], edge=message["edge"])
    if kind == CALLER_TEXT:
        text = message.get("text")
        text = " ".join(text.split()) if isinstance(text, str) else ""
        if not 0 < len(text) <= MAX_CALLER_TEXT_CHARACTERS:
            raise PageMessageError(f"'text' must be text with 1 to {MAX_CALLER_TEXT_CHARACTERS} characters")
        return {"type": CALLER_TEXT, "time_ms": _number(message, "time_ms"), "text": text}
    if kind == CALLER_TYPING:
        return {"type": CALLER_TYPING}
    raise PageMessageError(f"unknown message type {kind!r}")


def event_to_dict(event: Any) -> dict:
    """Convert a sideband event from the OpenAI package to a plain dict."""
    if isinstance(event, dict):
        return event
    return event.to_dict()


async def call_listeners(listeners: Iterable[ModuleType], function_name: str, *args: Any) -> None:
    """Call function_name on every listener that defines the function.

    An exception in one listener is written to the log. The other listeners still run.
    """
    for listener in listeners:
        function = getattr(listener, function_name, None)
        if function is None:
            continue
        try:
            result = function(*args)
            if inspect.isawaitable(result):
                await result
        except Exception:
            log.exception("Listener %s failed in %s", listener.__name__, function_name)
