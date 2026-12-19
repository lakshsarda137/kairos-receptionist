"""Speech from typed text, made on this computer with Piper. Piper runs on macOS, Windows and Linux.

make_speech() returns the sound as a WAV file in memory. No loudspeaker plays the sound:
receptionist/typed_text.py sends the sound to the page, and the page puts the sound into the call.

The first use of a voice downloads the voice file (60 to 80 MB) from https://huggingface.co/rhasspy/piper-voices into
the folder voices/. The download sends no text of the caller. Later, Piper needs no network.
Licenses: piper-tts has the GPL-3.0 license. The English voice has the CC BY 4.0 license (data: LibriTTS-R,
http://www.openslr.org/141/). The Spanish voice has the Apache 2.0 license.
"""

from __future__ import annotations

import io
import logging
import re
import threading
import wave
from typing import Any

from receptionist.settings import PROJECT_FOLDER

log = logging.getLogger(__name__)

VOICES_FOLDER = PROJECT_FOLDER / "voices"
ENGLISH = "en"
SPANISH = "es"
# On 19 December 2026, a local speech recognition program understood "yes", "no" and "yep" from this English voice.
# The program did not understand the three words from the voices ljspeech and norman.
VOICES = {ENGLISH: "en_US-libritts_r-medium", SPANISH: "es_MX-claude-high"}

# Frequent words of each language. A word that both languages have, such as "no" or "me", is in no list.
_ENGLISH_WORDS = frozenset(
    "the is are was i i'd i'll i'm my you your it's that this and or for to of on at in with do does can could would what when how"
    " where which have has want need like book appointment cleaning please thanks thank yes yeah yep hi hello name cancel move"
    " monday tuesday wednesday thursday friday saturday sunday first second time morning afternoon".split()
)
_SPANISH_WORDS = frozenset(
    "el la los las un una es soy mi su y o para de del en con por que qué cuál cuándo cuánto cómo dónde hay tiene tienen quiero"
    " necesito quisiera puedo puede cita limpieza gracias sí hola llamo nombre buenos buenas días tardes cancelar cambiar"
    " lunes martes miércoles jueves viernes sábado domingo primera segunda hora mañana tarde español favor".split()
)
# A phone number: 7 or more digits, also with spaces, points, hyphens and parentheses. A date such as 1985-04-12 does not match.
_PHONE_NUMBER = re.compile(r"(?<![\w/-])(?!\d{4}-\d{1,2}-\d{1,2}(?!\d))(?!\d{1,2}[-.]\d{1,2}[-.]\d{4}(?!\d))\+?\(?\d(?:[\s().-]*\d){6,}(?![\w/])")

_voices: dict[str, Any] = {}
_lock = threading.Lock()


def language_of(text: str, previous: str = ENGLISH) -> str:
    """Return the language of the text, "en" or "es". Without a clear sign, such as for a name, return the previous language."""
    if "¿" in text or "¡" in text:
        return SPANISH
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", text.lower().replace("’", "'"))
    english = sum(word in _ENGLISH_WORDS for word in words)
    spanish = sum(word in _SPANISH_WORDS for word in words)
    if english == spanish:
        return previous
    return ENGLISH if english > spanish else SPANISH


def spoken_form(text: str) -> str:
    """Return the text in the form that Piper reads well: the digits of a phone number one by one, a capital letter and a mark at the end."""
    def digits(match: re.Match) -> str:
        groups = re.findall(r"\d+", match.group())
        return ", ".join(" ".join(group) for group in groups)

    text = _PHONE_NUMBER.sub(digits, text)
    text = text[:1].upper() + text[1:]
    return text if text[-1:] in ".!?" else text + "."


def _voice(language: str) -> Any:
    """Return the loaded voice. The first call loads the voice, and downloads the voice file when the file is missing."""
    if language not in _voices:
        # The import is here, so a call without typed text does not load Piper.
        from piper_tts import PiperVoice
        from piper_tts.download_voices import download_voice

        name = VOICES[language]
        path = VOICES_FOLDER / f"{name}.onnx"
        if not path.exists() or not path.with_suffix(".onnx.json").exists():
            log.info("Downloading the voice %s for the typed mode (60 to 80 MB)", name)
            VOICES_FOLDER.mkdir(exist_ok=True)
            download_voice(name, VOICES_FOLDER)
        voice = PiperVoice.load(path)
        # The first speech of a voice takes about 0.4 seconds longer than the next speech.
        voice.synthesize_wav("Hello.", wave.open(io.BytesIO(), "wb"))
        _voices[language] = voice
    return _voices[language]


def prepare() -> None:
    """Download and load each voice. The server calls prepare() in a thread at the start, so the first message does not wait."""
    for language in VOICES:
        with _lock:
            _voice(language)


def make_speech(text: str, language: str) -> tuple[bytes, float]:
    """Return the speech as a WAV file and the length of the speech in seconds. The function blocks, so call it in a thread."""
    with _lock:
        voice = _voice(language)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as file:
            voice.synthesize_wav(spoken_form(text), file)
    with wave.open(io.BytesIO(buffer.getvalue())) as file:
        seconds = file.getnframes() / file.getframerate()
    return buffer.getvalue(), seconds
