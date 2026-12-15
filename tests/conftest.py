"""Settings shared by every test file.

The server test in tests/test_interruption.py loads the real listener modules, and
receptionist/listeners/call_log.py then writes a log file. This fixture sets the log
folder to a temporary folder, so no test writes into saved_calls/ in the project folder.
call_log.py reads RECEPTIONIST_LOG_FOLDER each time the module is loaded.
"""

import pytest


@pytest.fixture(autouse=True)
def temporary_log_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("RECEPTIONIST_LOG_FOLDER", str(tmp_path / "logs"))
