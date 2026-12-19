"""Tests for receptionist/pending_writes.py.

Each test builds a transcript list in the format of read_transcript() in
receptionist/listeners/transcript.py. No test sends a request over the network.
"""

import pytest

from receptionist.pending_writes import (
    CONFIRMATION_REQUIRED,
    CONFIRMATION_STILL_REQUIRED,
    RUN,
    STORE,
    WAIT,
    PendingWrites,
    canonical_arguments,
    caller_reply_after_reading,
    confirmation_request,
    mark_transcript,
    same_details,
    waiting_result,
)

BOOKING = {"patient_id": "patient-1", "slot_id": "slot-1", "reason": "Cleaning"}


def entry(speaker, text):
    return {"speaker": speaker, "text": text, "start_ms": None, "end_ms": None}


# The caller's words in the call of 2026-12-15 10:31. The server booked the visit after these words.
QUESTION = "When did I say it's a cleaning and an exam"


def request_transcript():
    return [
        entry("receptionist", "Hello, how can I help?"),
        entry("caller", "Book Maria Gonzalez on Monday at nine for a cleaning."),
    ]


def with_reading(transcript):
    return [*transcript, entry("receptionist", "Maria, Monday at nine for a cleaning. Shall I book the visit?")]


def with_yes(transcript):
    return [*transcript, entry("caller", "Yes.")]


# ---------------------------------------------------------------- same details


def test_same_details_needs_equal_arguments():
    assert same_details(BOOKING, dict(BOOKING))
    assert not same_details(BOOKING, {**BOOKING, "slot_id": "slot-3"})
    assert not same_details(BOOKING, {"patient_id": "patient-1", "slot_id": "slot-1"})


def test_same_details_ignores_key_order_spaces_letter_case_and_missing_optional_values():
    reordered = {"reason": "  cleaning ", "slot_id": "slot-1", "patient_id": "patient-1"}
    assert same_details(BOOKING, reordered)
    assert same_details({"patient_id": "patient-1", "reason": None}, {"patient_id": "patient-1"})
    assert canonical_arguments({"a": "X  Y", "b": [1, " Z "]}) == canonical_arguments({"b": [1, "z"], "a": "x y"})


# ---------------------------------------------------------------- new caller speech


def test_caller_speech_after_the_reading_counts():
    transcript = request_transcript()
    mark = mark_transcript(transcript)
    assert not caller_reply_after_reading(transcript, mark)
    assert not caller_reply_after_reading(with_reading(transcript), mark)
    assert caller_reply_after_reading(with_yes(with_reading(transcript)), mark)


def test_more_words_in_the_caller_entry_of_the_request_do_not_count():
    """The transcript listener adds a caller delta to the last caller entry. The request entry can grow."""
    transcript = request_transcript()
    mark = mark_transcript(transcript)
    longer = [*transcript[:-1], entry("caller", transcript[-1]["text"] + " Yes, yes.")]
    assert not caller_reply_after_reading(longer, mark)


def test_the_reading_can_extend_the_receptionist_entry_of_the_mark():
    """The receptionist said "One moment." before the mark. The reading of the details joins the same entry."""
    transcript = [*request_transcript(), entry("receptionist", "One moment.")]
    mark = mark_transcript(transcript)
    read = [*transcript[:-1], entry("receptionist", "One moment. Maria, Monday at nine. Shall I book the visit?")]
    assert not caller_reply_after_reading(read, mark)
    assert caller_reply_after_reading(with_yes(read), mark)


def test_caller_speech_before_any_reading_does_not_count():
    """The caller speaks after "One moment." but before the receptionist reads the details."""
    transcript = [*request_transcript(), entry("receptionist", "One moment.")]
    mark = mark_transcript(transcript)
    assert not caller_reply_after_reading(with_yes(transcript), mark)


def test_the_reply_is_the_last_caller_entry_after_the_reading():
    transcript = request_transcript()
    mark = mark_transcript(transcript)
    asked = [*with_reading(transcript), entry("caller", QUESTION)]
    assert caller_reply_after_reading(asked, mark).text == QUESTION
    answered = [*asked, entry("receptionist", "Sorry. Shall I book the visit?"), entry("caller", "Yes.")]
    assert caller_reply_after_reading(answered, mark).text == "Yes."


def test_a_thank_you_after_the_yes_does_not_replace_the_yes():
    """The caller says "Thanks." while the backend model still works on the yes."""
    transcript = request_transcript()
    mark = mark_transcript(transcript)
    thanked = [*with_yes(with_reading(transcript)), entry("receptionist", "One moment."), entry("caller", "Thanks.")]
    assert caller_reply_after_reading(thanked, mark).text == "Yes."
    only_thanks = [*with_reading(transcript), entry("caller", "Great, thank you.")]
    assert caller_reply_after_reading(only_thanks, mark).text == "Great, thank you."


def test_an_empty_transcript_has_a_mark():
    mark = mark_transcript([])
    assert not caller_reply_after_reading([], mark)
    assert caller_reply_after_reading([entry("receptionist", "Shall I book?"), entry("caller", "Yes.")], mark)


# ---------------------------------------------------------------- the stored write


def test_the_first_request_is_stored_and_not_run():
    writes = PendingWrites()
    check = writes.check("book_appointment", BOOKING, "item_1", request_transcript())
    assert check.action == STORE
    assert check.replaced is None
    assert writes.current.tool_name == "book_appointment"
    assert writes.current.arguments == BOOKING
    assert writes.current.delegation_id == "item_1"


def test_the_same_request_after_new_caller_speech_runs_the_stored_arguments():
    writes = PendingWrites()
    transcript = request_transcript()
    stored = writes.check("book_appointment", BOOKING, "item_1", transcript).write
    writes.question_sent(stored, transcript)
    same_with_other_spacing = {**BOOKING, "reason": "cleaning "}
    check = writes.check("book_appointment", same_with_other_spacing, "item_2", with_yes(with_reading(transcript)))
    assert check.action == RUN
    # The write runs with the arguments that the receptionist read to the caller.
    assert check.write.arguments == BOOKING
    assert writes.current is None


def test_the_same_request_without_new_caller_speech_waits():
    writes = PendingWrites()
    transcript = request_transcript()
    stored = writes.check("book_appointment", BOOKING, "item_1", transcript).write
    writes.question_sent(stored, transcript)
    check = writes.check("book_appointment", BOOKING, "item_2", with_reading(transcript))
    assert check.action == WAIT
    assert writes.current.delegation_id == "item_1"
    # The mark of the first request stays. A yes after the reading still runs the write.
    assert writes.check("book_appointment", BOOKING, "item_3", with_yes(with_reading(transcript))).action == RUN


@pytest.mark.parametrize("reply", [QUESTION, "Great, thank you.", "No.", "Yes, but on Thursday."])
def test_a_reply_without_a_clear_agreement_waits_and_a_later_yes_runs_the_write(reply):
    writes = PendingWrites()
    transcript = request_transcript()
    stored = writes.check("book_appointment", BOOKING, "item_1", transcript).write
    writes.question_sent(stored, transcript)
    replied = [*with_reading(transcript), entry("caller", reply)]
    check = writes.check("book_appointment", BOOKING, "item_2", replied)
    assert check.action == WAIT
    assert check.caller_reply == reply
    assert writes.current.delegation_id == "item_1"
    asked_again = with_yes([*replied, entry("receptionist", "Shall I book the visit?")])
    assert writes.check("book_appointment", BOOKING, "item_3", asked_again).action == RUN


def check_after(*entries):
    """Store the booking, send the question, add the entries and request the booking again. Return the action."""
    writes = PendingWrites()
    transcript = request_transcript()
    stored = writes.check("book_appointment", BOOKING, "item_1", transcript).write
    writes.question_sent(stored, transcript)
    return writes.check("book_appointment", BOOKING, "item_2", [*transcript, *entries]).action


ASK = entry("receptionist", "Maria, Monday at nine for a cleaning. Shall I book the visit?")
PARKING = [entry("caller", "Is there parking?"), entry("receptionist", "Yes, behind the building.")]


@pytest.mark.parametrize("reply", ["Okay.", "Sounds good.", "Okay, sounds good, thank you."])
def test_okay_runs_the_write_only_directly_after_the_confirmation_question(reply):
    okay = entry("caller", reply)
    assert check_after(ASK, okay) == RUN
    # The receptionist read the details and asked no question.
    assert check_after(entry("receptionist", "Maria, Monday at nine for a cleaning."), okay) == WAIT
    # The caller accepts the answer about parking, not the booking.
    assert check_after(ASK, *PARKING, okay) == WAIT
    # The receptionist asks again, and "okay" then answers the question.
    assert check_after(ASK, *PARKING, entry("receptionist", "Shall I book the visit?"), okay) == RUN
    assert check_after(ASK, entry("caller", "No."), entry("receptionist", "No problem."), okay) == WAIT


def test_a_later_okay_does_not_replace_an_earlier_answer():
    one_moment = entry("receptionist", "One moment.")
    assert check_after(ASK, entry("caller", "Yes."), one_moment, entry("caller", "Okay.")) == RUN
    assert check_after(ASK, entry("caller", "Okay."), one_moment, entry("caller", "Thanks.")) == RUN
    assert check_after(ASK, entry("caller", "Okay."), one_moment, entry("caller", "Wait, not Monday.")) == WAIT


def test_a_question_before_the_reading_mark_does_not_count():
    """The same receptionist entry has an older question before the mark and no new question after the mark."""
    writes = PendingWrites()
    transcript = [*request_transcript(), entry("receptionist", "Is that correct?")]
    stored = writes.check("book_appointment", BOOKING, "item_1", transcript).write
    writes.question_sent(stored, transcript)
    later = [*transcript[:-1], entry("receptionist", "Is that correct? One moment."), entry("caller", "Okay.")]
    assert writes.check("book_appointment", BOOKING, "item_2", later).action == WAIT


def test_a_yes_before_the_server_sent_the_question_waits():
    """The server has not sent the confirmation question yet, so no receptionist speech is the reading."""
    writes = PendingWrites()
    transcript = request_transcript()
    writes.check("book_appointment", BOOKING, "item_1", transcript)
    later = with_yes([*transcript, entry("receptionist", "One moment.")])
    assert writes.check("book_appointment", BOOKING, "item_2", later).action == WAIT


def test_receptionist_speech_before_the_question_is_not_the_reading():
    """ "One moment." and the caller's yes come before the server sends the question. Only a later reading and yes count."""
    writes = PendingWrites()
    transcript = request_transcript()
    stored = writes.check("book_appointment", BOOKING, "item_1", transcript).write
    early = with_yes([*transcript, entry("receptionist", "One moment.")])
    assert writes.question_sent(stored, early) is True
    assert writes.check("book_appointment", BOOKING, "item_2", early).action == WAIT
    assert writes.check("book_appointment", BOOKING, "item_3", with_yes(with_reading(early))).action == RUN


def test_only_the_first_sent_question_sets_the_reading_mark():
    """A later result that asks for the yes again does not move the mark past a yes that the caller already said."""
    writes = PendingWrites()
    transcript = request_transcript()
    stored = writes.check("book_appointment", BOOKING, "item_1", transcript).write
    writes.question_sent(stored, transcript)
    answered = with_yes(with_reading(transcript))
    assert writes.question_sent(writes.current, answered) is False
    assert writes.check("book_appointment", BOOKING, "item_2", answered).action == RUN


def test_a_question_for_a_replaced_write_does_not_set_the_reading_mark():
    writes = PendingWrites()
    transcript = request_transcript()
    old = writes.check("book_appointment", BOOKING, "item_1", transcript).write
    changed = {**BOOKING, "slot_id": "slot-3"}
    writes.check("book_appointment", changed, "item_2", transcript)
    assert writes.question_sent(old, transcript) is False
    assert writes.current.reading_mark is None


def test_a_question_without_a_stored_write_changes_nothing():
    writes = PendingWrites()
    old = PendingWrites().check("book_appointment", BOOKING, "item_1", request_transcript()).write
    assert writes.question_sent(old, request_transcript()) is False
    assert writes.current is None


def test_changed_details_discard_the_stored_write_and_store_the_new_write():
    writes = PendingWrites()
    transcript = request_transcript()
    writes.check("book_appointment", BOOKING, "item_1", transcript)
    later = with_yes(with_reading(transcript))
    changed = {**BOOKING, "slot_id": "slot-3"}
    check = writes.check("book_appointment", changed, "item_2", later)
    assert check.action == STORE
    assert check.replaced.arguments == BOOKING
    assert writes.current.arguments == changed
    # The new write needs a new reading and a new yes.
    assert writes.check("book_appointment", changed, "item_3", later).action == WAIT


def test_a_different_write_tool_discards_the_stored_write():
    writes = PendingWrites()
    transcript = request_transcript()
    writes.check("book_appointment", BOOKING, "item_1", transcript)
    check = writes.check("cancel_appointment", {"appointment_id": "appointment-1"}, "item_2", with_yes(with_reading(transcript)))
    assert check.action == STORE
    assert check.replaced.tool_name == "book_appointment"
    assert writes.current.tool_name == "cancel_appointment"


def test_discard_removes_the_stored_write():
    writes = PendingWrites()
    writes.check("book_appointment", BOOKING, "item_1", request_transcript())
    discarded = writes.discard()
    assert discarded.tool_name == "book_appointment"
    assert writes.current is None
    assert writes.discard() is None


# ---------------------------------------------------------------- results for the backend model


def test_the_confirmation_request_asks_the_backend_model_for_a_yes():
    result = confirmation_request("book_appointment", BOOKING)
    assert result["ok"] is False
    assert result["error_code"] == CONFIRMATION_REQUIRED
    assert result["stored_write"] == {"tool": "book_appointment", "arguments": BOOKING}
    assert "yes" in result["error"]
    assert "book_appointment" in result["error"]


def test_the_waiting_result_names_the_missing_yes():
    result = waiting_result("book_appointment", BOOKING)
    assert result["ok"] is False
    assert result["error_code"] == CONFIRMATION_STILL_REQUIRED
    assert "yes" in result["error"]


def test_the_waiting_result_repeats_a_reply_that_is_not_a_clear_yes():
    result = waiting_result("book_appointment", BOOKING, QUESTION)
    assert result["error_code"] == CONFIRMATION_STILL_REQUIRED
    assert QUESTION in result["error"]
    assert "not a clear yes" in result["error"]
    assert "has not answered" not in result["error"]
