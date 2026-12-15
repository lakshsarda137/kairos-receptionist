"""Replay tests: run the server code again on the saved log of a real call, with no API cost.

Saved responses from the log replace GPT-Live and the backend model. Saved audio measurements
from the log replace the browser page. The tools run as in a real call. The replay compares
the tool calls and the tool delays with the saved call. The replay does not compare the reply text.

Run the replay of a folder of saved calls:

    uv run python -m replay saved_calls/

Run the replay tests:

    uv run pytest tests/test_replay.py
    REPLAY_FOLDER=saved_calls/run_1 uv run pytest tests/test_replay.py

replay/runner.py describes the steps of one replay. replay/saved_call.py describes the records
that the replay reads from a saved call log.
"""

from replay.runner import ReplayReport, replay_call, run_replay
from replay.saved_call import SavedCallError, read_saved_call

__all__ = ["ReplayReport", "SavedCallError", "read_saved_call", "replay_call", "run_replay"]
