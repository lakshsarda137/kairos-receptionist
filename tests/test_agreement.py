"""Tests for receptionist/agreement.py: the check that a caller's reply is a clear agreement and not a question."""

import pytest

from receptionist.agreement import asks_for_confirmation, is_clear_agreement, is_courtesy, is_okay_reply, is_question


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


@pytest.mark.parametrize("reply", [
    "Okay", "okay.", "OK", "Sounds good", "That sounds good to me.", "Okay, sounds good, thanks", "Um, okay", "Okay, please", "Sounds good. Thank you. Bye.",
])
def test_okay_and_sounds_good(reply):
    assert is_okay_reply(reply)
    # Without the confirmation question, the same words are no agreement.
    assert not is_clear_agreement(reply)


@pytest.mark.parametrize("reply", [
    "", "Okay?", "Okay, let me think about it", "Okay, but make it Thursday", "Okay, no", "Okay, what time was it", "Sounds good, but not on Monday",
    "That doesn't sound good", "Great, thank you. Bye.", "Thanks", "Okay, I'll call back",
])
def test_other_words_with_okay_are_no_okay_reply(reply):
    assert not is_okay_reply(reply)


@pytest.mark.parametrize("speech", [
    # The questions of GPT-Live in the calls of 15 and 19 December 2026.
    "You're set to book a teeth cleaning for Monday, December twenty-first at nine a.m. with Dr. Lena Park. Please say yes to confirm.",
    "I have a request to book Maria Gonzales for Wednesday, December sixteenth, at nine a.m. for a cleaning and exam. Do you confirm?",
    "Maria Gonzalez, may I book your teeth cleaning for Tuesday, December 15th",
    "Shall I book the cleaning for Monday at nine a.m.?", "Shall I book Monday with Dr. Park?", "Shall I book Monday at two o'clock?", "Would you like me to cancel it?", "Monday at nine. Is that correct?",
    "Lucía, lunes a las nueve. ¿Confirma la cita?", "¿Quiere que lo cancele?", "Por favor, diga que sí para confirmar.",
])
def test_a_confirmation_question(speech):
    assert asks_for_confirmation(speech)


@pytest.mark.parametrize("speech", [
    "", "Yes, there is parking behind the building.", "One moment.", "Anything else I can help with?", "What would you like me to change?",
    "Shall I book nine or ten thirty?", "Please say yes to confirm. There is parking behind the building.", "¿Qué quiere que cambie?",
])
def test_other_speech_is_no_confirmation_question(speech):
    assert not asks_for_confirmation(speech)
