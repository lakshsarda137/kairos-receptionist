"""Name matching for find_patient: exact words first, then words with a small spelling difference.

A spoken name reaches the backend through the speech transcript, which can spell a name
differently from the patient record, for example "Gonzales" for "Gonzalez". name_match()
accepts one changed, added or removed letter in a word of MIN_CLOSE_WORD_LENGTH letters or more.

find_patient compares the name only with the records that have the exact date of birth.
find_patient returns the exact matches when at least one record matches exactly. When no record
matches exactly and one record is close, find_patient returns the close match with CLOSE_MATCH_NOTE.
"""

from __future__ import annotations

from typing import Sequence

EXACT = "exact"
CLOSE = "close"

# The most letter changes in one word. A change is one changed, added or removed letter.
MAX_LETTER_CHANGES = 1
# Shorter words must match exactly, because one letter changes a short name too much, for example "Ann" and "Dan".
MIN_CLOSE_WORD_LENGTH = 4

CLOSE_MATCH_NOTE = (
    "The date of birth matches. The name in the record differs by one letter in a word from the spelling that the caller gave. "
    "Use the record. Do not ask the caller whether the record is right. In your reply, say the name of the record "
    "as the record spells the name, and continue with the next step, for example the open times."
)


def letter_changes(first: str, second: str, limit: int = MAX_LETTER_CHANGES) -> int:
    """Return the number of changed, added or removed letters between two words. Stop counting above limit."""
    if abs(len(first) - len(second)) > limit:
        return limit + 1
    previous = list(range(len(second) + 1))
    for row, letter in enumerate(first, start=1):
        current = [row]
        for column, other in enumerate(second, start=1):
            current.append(min(previous[column] + 1, current[column - 1] + 1, previous[column - 1] + (letter != other)))
        if min(current) > limit:
            return limit + 1
        previous = current
    return previous[-1]


def _close(word: str, name_word: str) -> bool:
    if min(len(word), len(name_word)) < MIN_CLOSE_WORD_LENGTH:
        return False
    return letter_changes(word, name_word) <= MAX_LETTER_CHANGES


def name_match(query_words: Sequence[str], name_words: Sequence[str]) -> str | None:
    """Return EXACT when each query word is a word of the name, CLOSE when each query word is equal or close
    to a word of the name, otherwise None. The words must be in lower case."""
    if all(word in name_words for word in query_words):
        return EXACT
    if all(word in name_words or any(_close(word, name_word) for name_word in name_words) for word in query_words):
        return CLOSE
    return None
