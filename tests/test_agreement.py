"""Tests for receptionist/agreement.py: the check that a caller's reply is a clear agreement and not a question."""

import pytest

from receptionist.agreement import is_clear_agreement, is_courtesy, is_question


@pytest.mark.parametrize("reply", [
    "Yes.", " yes", "Yeah", "Yep, go ahead", "Yes, please book it.", "Um, yes please", "Yes please do it",
    "That's right.", "That’s right", "Correct", "Sure", "Please go ahead", "Absolutely", "Of course", "I confirm",
    "Yes, cancel it", "Yes, that's what I want",
    "Sí", "Sí, por favor", "si", "Si por favor", "Si, gracias", "Claro que sí", "Correcto", "Por supuesto",
    "De acuerdo", "Adelante", "Así es", "Confirmo", "Exacto",
])
def test_a_clear_agreement(reply):
    assert is_clear_agreement(reply)


@pytest.mark.parametrize("reply", [
    # The caller's words in the call of 2026-12-15 10:31. The transcript has no question mark.
    "When did I say it's a cleaning and an exam",
    "When did I say yes to a cleaning",
    "Yes?", "Yes, but when is it", "Yes, is there parking", "Yes please can you tell me the price", "Is that correct",
    "Are you sure", "Did I say yes", "Sure, what time was it",
    "¿Sí?", "Sí, ¿a qué hora es?", "Sí, cuándo es", "Claro, puede decirme el precio",
])
def test_a_question_is_not_an_agreement(reply):
    assert is_question(reply)
    assert not is_clear_agreement(reply)


@pytest.mark.parametrize("reply", [
    "", "No", "No, that's not right", "That's not correct", "I'm not sure", "I don't think that's right", "Yes, but make it Thursday",
    "Wait, yes, no", "I want to make sure the time is good", "Great, thank you. Bye.", "Okay", "Hmm", "I was there yesterday",
    "No", "No, gracias", "No es correcto", "Sí, pero el jueves", "Espere", "Gracias", "Si puedo, el jueves",
])
def test_a_refusal_or_an_unclear_reply_is_not_an_agreement(reply):
    assert not is_clear_agreement(reply)


def test_courtesy_words_alone():
    assert is_courtesy("Thanks.") and is_courtesy("Okay, thank you so much!") and is_courtesy("Muchas gracias")
    assert not is_courtesy("No thanks") and not is_courtesy("Yes, thanks") and not is_courtesy("")
