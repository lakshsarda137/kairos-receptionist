"""Settings shared by every test file.

Every test uses the dental sector, whatever the value of SECTOR in .env. A test that needs another
sector replaces receptionist.sector.current_sector with monkeypatch. REAL_CURRENT_SECTOR is the function
of receptionist/sector.py, for the tests of current_sector() itself.

The server test in tests/test_interruption.py loads the real listener modules, and
receptionist/listeners/call_log.py then writes a log file. This fixture sets the log
folder to a temporary folder, so no test writes into saved_calls/ in the project folder.
call_log.py reads RECEPTIONIST_LOG_FOLDER each time the module is loaded.
"""

import pytest

from receptionist import sector as sector_module

REAL_CURRENT_SECTOR = sector_module.current_sector
TEST_SECTOR = "dental"
# The test modules import the listener modules when pytest collects the tests, before any fixture runs.
# The replacement is made here, at import of this file, so the listener modules also read the dental sector.
sector_module.current_sector = lambda: sector_module.load_sector(TEST_SECTOR)


@pytest.fixture(autouse=True)
def temporary_log_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("RECEPTIONIST_LOG_FOLDER", str(tmp_path / "logs"))


@pytest.fixture(autouse=True)
def no_warm_up_request(monkeypatch):
    """The delegation listener opens the connection to OpenAI at the start of each call. No test opens the connection."""
    async def warm_up(self):
        pass

    monkeypatch.setattr("receptionist.backend.openai_client.OpenAIBackendClient.warm_up", warm_up, raising=False)


@pytest.fixture
def real_current_sector():
    """Return the current_sector() function of receptionist/sector.py, which reads the setting SECTOR."""
    return REAL_CURRENT_SECTOR
