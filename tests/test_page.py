"""Runs the tests of the browser page (tests/page/) with Node. The tests need no browser, microphone or network."""

import shutil
import subprocess
from pathlib import Path

import pytest

from receptionist.events import MAX_CALLER_TEXT_CHARACTERS

PROJECT_FOLDER = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_the_typed_mode_of_the_page():
    result = subprocess.run(
        ["node", "--test", "tests/page/typed_mode.test.mjs"], cwd=PROJECT_FOLDER, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_text_box_has_the_length_limit_of_the_server():
    assert f'maxlength="{MAX_CALLER_TEXT_CHARACTERS}"' in (PROJECT_FOLDER / "web" / "index.html").read_text()
