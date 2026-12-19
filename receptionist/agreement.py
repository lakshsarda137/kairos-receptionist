"""The check that a caller's reply is a clear agreement, in English or in Spanish.

receptionist/pending_writes.py runs a stored write only when the caller's reply is an agreement. Two functions check the reply:
is_clear_agreement() accepts a word such as "yes" after the reading of the details. is_okay_reply() accepts "okay" and
"sounds good". The caller also says "okay" after any other answer of the receptionist, such as an answer about parking.
receptionist/pending_writes.py therefore uses is_okay_reply() only when asks_for_confirmation() returns True for the
receptionist speech directly before the reply.

A reply is a clear agreement when the three conditions are true:
1. The reply contains an agreement word, such as "yes", "correct" or "sí".
2. The reply is not a question.
3. The reply contains no word that refuses or limits the agreement, such as "no", "not", "but" or "wait".

The transcript of a caller often has no question mark. Example from the call of 2026-12-15 10:31:
"When did I say it's a cleaning and an exam". is_question() therefore also checks the word order.

A reply that fails the check costs one more question to the caller. A wrong agreement writes a wrong
appointment. The word lists therefore leave out unclear words, such as "great" and "perfect".
"""

from __future__ import annotations

import re
import unicodedata

_AGREEMENT = re.compile(
    r"\b(?:yes|yeah|yep|yup|yea|correct|absolutely|definitely|certainly|exactly|agreed|confirmed"
    r"|i agree|i confirm|of course|go ahead|please do|book it|that works|that's right|that is right"
    r"|claro|correcto|por supuesto|de acuerdo|confirmo|confirmado|adelante|asi es|exacto|exactamente)\b"
    r"|(?<!make )(?<!making )\bsure\b"
)
# "sí" with the accent means yes. "si" without the accent can also mean "if", as in "si puedo".
# "si" therefore counts only at the start of the reply, alone or before one of the listed words.
_SI_WITH_ACCENT = re.compile(r"\bsí\b")
_SI_WITHOUT_ACCENT = re.compile(r"^\W*si(?:\s*$|\s*[,.!;]|\s+(?:por favor|gracias|claro|correcto|confirmo|si|esta bien)\b)")

_REFUSAL = re.compile(
    r"\b(?:no|not|nope|nah|never|cannot|wrong|wait|hold on|but|instead|actually|unless|except"
    r"|nunca|tampoco|pero|espera|espere|en vez)\b|n't\b"
)

# Words at the start of a sentence that is_question() skips, as in "Um, yes, is there parking".
_OPENING = re.compile(
    r"^(?:(?:um|uh|er|hmm|well|so|and|oh|okay|ok|yes|yeah|yep|sure|correct|please|thanks|thank you|sorry"
    r"|si|claro|bueno|pues|y|gracias|por favor)\b\s*)+"
)
_QUESTION_START = re.compile(
    r"^(?:(?:who|what|when|where|why|how|which|whose)\b"
    r"|(?:does|did|is|are|was|were|am|can|could|will|would|should|has|had|may)"
    r" (?:i|you|we|they|he|she|it|that|this|there|the|my|your|a|an)\b"
    r"|(?:do|have) (?:i|you|we|they)\b"
    r"|(?:por que|cual|cuales|cuando|cuanto|cuanta|donde|quien|puedo|puede|puedes|podria|podrias)\b)"
)
_QUESTION_ANYWHERE = re.compile(
    r"\b(?:who|what|when|where|why|how|which) (?:do|does|did|is|are|was|were|can|could|will|would|should|have|has)\b"
)
# In Spanish, these words have the accent only in a question or an exclamation.
_SPANISH_QUESTION_WORD = re.compile(r"\b(?:qué|cuál|cuáles|cuándo|cuánto|cuánta|cuántos|cuántas|cómo|dónde|quién|quiénes)\b")

_COURTESY_WORDS = frozenset(
    "thanks thank you so much very great good perfect okay ok bye goodbye mm hm hmm uh um"
    " gracias muchas muy bien perfecto adios".split()
)


# "okay" and "sounds good". Every other word of the reply must be in _OKAY_FILLER, so "Okay, let me think" is no agreement.
_OKAY = re.compile(r"\b(?:okay|ok|(?:that )?sounds good(?: to me)?)\b")
_OKAY_FILLER = frozenset(
    "um uh oh well then please thanks thank you so much very great good perfect bye goodbye"
    " por favor gracias muchas muy bien perfecto adios".split()
)

# The last sentence of the receptionist asks for the yes to a change, as in "Please say yes to confirm" or "Shall I book it?".
_CHANGE_VERB = r"(?:go ahead|book|schedule|reserve|cancel|move|reschedule|change|make|proceed|send|submit|save|pass)"
_CONFIRMATION_QUESTION = re.compile(
    r"\b(?:confirm|say yes"
    rf"|(?:shall|should|may|can|could) i (?:please )?(?:now )?{_CHANGE_VERB}|(?:like|want) me to {_CHANGE_VERB}"
    r"|is (?:that|this|everything|it all) (?:right|correct|okay|ok|all right)|(?:does|do) (?:that|this|those details) (?:sound|look|work)"
    r"|confirma|confirmar|confirmas|confirme|diga que si|diga si|digame que si"
    r"|es correcto|esta bien|le parece bien|(?:quiere|desea) que (?:lo|la|le)? ?(?:reserve|agende|cancele|cambie|programe|envie))\b"
)
# A sentence that offers a choice or asks for a detail, such as "What would you like me to change?", is no confirmation question.
_OTHER_QUESTION = re.compile(r"\b(?:who|what|when|where|why|how|which|whose|or|o(?!'))\b")
_ABBREVIATION = re.compile(r"\b(?:([ap])\.\s?m\b\.?|(dra?|mrs?|ms)\.)")


def _lower(text: str) -> str:
    """Return the text in lower case, with single spaces and straight apostrophes. The accents stay."""
    return " ".join(unicodedata.normalize("NFC", text).replace("’", "'").lower().split())


def _without_accents(text: str) -> str:
    return "".join(letter for letter in unicodedata.normalize("NFD", text) if not unicodedata.combining(letter))


def is_question(reply: str) -> bool:
    """True when the reply has a question mark, a question word in question position or the word order of a question."""
    text = _lower(reply)
    if "?" in text or "¿" in text or _SPANISH_QUESTION_WORD.search(text):
        return True
    plain = _without_accents(text)
    if _QUESTION_ANYWHERE.search(plain):
        return True
    sentences = (sentence.strip() for sentence in re.split(r"[.,;:!¡]+", plain))
    return any(_QUESTION_START.match(_OPENING.sub("", sentence)) for sentence in sentences)


def is_clear_agreement(reply: str) -> bool:
    """True when the reply has an agreement word, is not a question and has no word that refuses or limits the agreement."""
    text = _lower(reply)
    plain = _without_accents(text)
    agrees = _AGREEMENT.search(plain) or _SI_WITH_ACCENT.search(text) or _SI_WITHOUT_ACCENT.search(text)
    return bool(agrees) and not _REFUSAL.search(plain) and not is_question(reply)


def is_okay_reply(reply: str) -> bool:
    """True when the reply is only "okay" or "sounds good", also with courtesy words, as in "Okay, thank you".

    The reply is an agreement only directly after the confirmation question. The function does not check the question.
    """
    plain = _without_accents(_lower(reply))
    if not _OKAY.search(plain) or is_question(reply):
        return False
    return all(word in _OKAY_FILLER for word in re.findall(r"\w+", _OKAY.sub(" ", plain)))


def asks_for_confirmation(speech: str) -> bool:
    """True when the last sentence of the receptionist speech asks the caller for the yes to a change.

    GPT-Live words the question alone, so the function can miss a question. The receptionist then asks one more time after an "okay".
    """
    text = _ABBREVIATION.sub(lambda match: f"{match.group(1)}m" if match.group(1) else match.group(2), _lower(speech))
    sentences = [sentence for sentence in re.split(r"[.?!]+", text) if re.search(r"\w", sentence)]
    if not sentences:
        return False
    last = sentences[-1]
    plain = _without_accents(last)
    if _OTHER_QUESTION.search(plain) or _SPANISH_QUESTION_WORD.search(last):
        return False
    return _CONFIRMATION_QUESTION.search(plain) is not None


def is_courtesy(reply: str) -> bool:
    """True when every word of the reply is a courtesy word, as in "Okay, thank you"."""
    words = re.findall(r"\w+", _without_accents(_lower(reply)))
    return bool(words) and all(word in _COURTESY_WORDS for word in words)
