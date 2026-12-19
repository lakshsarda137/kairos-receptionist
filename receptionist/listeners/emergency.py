"""Emergency listener: tells GPT-Live to give the 911 instruction when the caller's words describe an emergency.

In the scripted call 08 of 2026-12-19, the caller reported a swollen face. GPT-Live first sent a backend request, so the 911
instruction started 7.8 seconds after the caller's speech. The emergency rules of the sector were already in the instructions of GPT-Live.

The listener compares the caller's words with EMERGENCY_WORDS. After a match, the listener sends GPT-Live one
session.instructions.append message, with no backend request. Each kind of emergency sends at most one message in a call.

The words are only a sign of an emergency. "I have no trouble breathing" also matches. GPT-Live therefore gets the instruction
to check the emergency rules of the sector, and GPT-Live decides. A missed word changes nothing: the emergency rules stay in the
instructions of GPT-Live and in every backend request.

in_emergency() tells the silence listener to send no "Go ahead, you were saying?" in a call with a 911 instruction.
"""

import logging
import re
import unicodedata

from receptionist.listeners.call_log import write_record
from receptionist.listeners.transcript import read_transcript

log = logging.getLogger(__name__)

INPUT_TRANSCRIPT = "session.input_transcript.delta"
EVENT_ID_PREFIX = "emergency_"
INSTRUCTION = (
    "The caller's words can describe an emergency. Check the emergency rules now. When a rule with 911 fits, say at once that the caller must "
    "hang up and call nine one one now. Say nothing else first, do not delegate, and do not say \"let me check\". "
    "When no rule fits, continue the call as before."
)

_SWELL = r"(?:swoll\w*|swell\w*|hinchad\w*|hinchazon)"
_FACE = r"(?:face|eyes?|tongue|lips?|mouth|throat|cheek|cara|ojos?|lengua|boca|garganta)"
_BREATH = r"(?:breath\w*|respir\w*)"
# The words in English and in Spanish, without accents and in lower case.
EMERGENCY_WORDS = {
    "swelling": re.compile(rf"\b{_FACE}\b.{{0,30}}\b{_SWELL}|\b{_SWELL}.{{0,30}}\b{_FACE}\b"),
    "breathing": re.compile(
        rf"\b(?:hard|harder|difficult\w*|trouble|struggl\w*|short\w*|can't|cannot|can not|unable|stopped|not|cuesta|puedo|dificultad|falta)\b.{{0,25}}\b{_BREATH}"
        r"|\bfalta de aire\b|\bthroat\b.{0,20}\b(?:tight|clos\w+)|\bchok(?:ing|ed)\b"
    ),
    "swallowing": re.compile(r"\b(?:hard|trouble|difficult\w*|can't|cannot|unable|puedo|cuesta)\b.{0,20}\b(?:swallow\w*|tragar)\b"),
    "chest": re.compile(r"\bchest\b.{0,30}\b(?:pain|hurt\w*|tight\w*|pressure|discomfort)|\b(?:pain|pressure|tightness|discomfort)\b.{0,20}\bchest\b|\bdolor\b.{0,20}\bpecho\b"),
    "bleeding": re.compile(r"\bbleed\w*\b.{0,30}\b(?:won't|will not|doesn't|does not|not) stop|\b(?:can't|cannot) stop\b.{0,20}\bbleed\w*|\bno (?:para|deja) de sangrar\b"),
    "fainting": re.compile(r"\b(?:faint(?:ed|ing)|passed out|passing out|unconscious|desmay\w*)\b"),
}
NINE_ONE_ONE = re.compile(r"\b(?:911|nine[ -]one[ -]one|nueve[ -]uno[ -]uno)\b")

# The longest part of the caller's latest words that the listener compares, in characters.
MAX_CHARACTERS = 300
# The name of the attribute on the Call object: the latest caller words and the kinds of emergency that were found.
STATE_ATTRIBUTE = "emergency_state"


def _plain(text: str) -> str:
    """Return the text in lower case, without accents, with straight apostrophes and single spaces."""
    decomposed = unicodedata.normalize("NFD", text.replace("’", "'").lower())
    return " ".join("".join(letter for letter in decomposed if not unicodedata.combining(letter)).split())


def emergency_kinds(words: str) -> set[str]:
    """Return the kinds of emergency that the words can describe."""
    plain = _plain(words)
    return {kind for kind, pattern in EMERGENCY_WORDS.items() if pattern.search(plain)}


def in_emergency(call) -> bool:
    """True when the caller's words described an emergency, or when the receptionist has said 911."""
    if getattr(call, STATE_ATTRIBUTE, {}).get("kinds"):
        return True
    return any(entry["speaker"] == "receptionist" and NINE_ONE_ONE.search(_plain(entry["text"])) for entry in read_transcript(call))


async def on_session_event(call, event: dict) -> None:
    if event.get("type") != INPUT_TRANSCRIPT:
        return
    state = getattr(call, STATE_ATTRIBUTE, None)
    if state is None:
        state = {"words": "", "kinds": set()}
        setattr(call, STATE_ATTRIBUTE, state)
    state["words"] = (state["words"] + (event.get("delta") or ""))[-MAX_CHARACTERS:]
    new = emergency_kinds(state["words"]) - state["kinds"]
    if not new:
        return
    state["kinds"] |= new
    write_record(call, "emergency_words", kinds=sorted(new))
    if call.sideband is None:
        return
    try:
        await call.sideband.session.instructions.append(
            content=INSTRUCTION, delegation_id=None, event_id=f"{EVENT_ID_PREFIX}{len(state['kinds'])}"
        )
    except Exception as error:
        log.error("Call %s: sending the emergency instruction failed: %s", call.session_id, type(error).__name__)
