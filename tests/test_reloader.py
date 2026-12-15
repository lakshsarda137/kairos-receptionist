"""Tests for receptionist/reloader.py. The tests use a temporary project folder and replace the restart."""

import asyncio
import os
import sys

import pytest

from receptionist import reloader


@pytest.fixture
def project(tmp_path):
    (tmp_path / "receptionist").mkdir()
    (tmp_path / "receptionist" / "server.py").write_text("x = 1\n")
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "rules.md").write_text("Rules.\n")
    (tmp_path / "sectors" / "dental" / "tests").mkdir(parents=True)
    (tmp_path / "sectors" / "dental" / "tests" / "test_a.py").write_text("x = 1\n")
    (tmp_path / "receptionist" / "__pycache__").mkdir()
    (tmp_path / "receptionist" / "__pycache__" / "server.cpython-312.pyc").write_text("compiled")
    (tmp_path / ".env").write_text("A=1\n")
    return tmp_path


def touch(path, text):
    path.write_text(text)
    stamp = path.stat().st_mtime_ns + 5_000_000_000
    os.utime(path, ns=(stamp, stamp))


def test_snapshot_watches_code_prompts_and_env_but_not_tests_or_compiled_files(project):
    names = {str(path.relative_to(project)) for path in reloader.snapshot(project)}
    assert names == {".env", "receptionist/server.py", "prompts/rules.md"}


def test_changed_files_lists_added_removed_and_changed_files(project):
    before = reloader.snapshot(project)
    touch(project / "prompts" / "rules.md", "New rules.\n")
    (project / "prompts" / "extra.md").write_text("Extra.\n")
    (project / ".env").unlink()
    changed = reloader.changed_files(before, reloader.snapshot(project))
    assert [str(path.relative_to(project)) for path in changed] == [".env", "prompts/extra.md", "prompts/rules.md"]


def test_restart_command_keeps_the_arguments():
    assert reloader.restart_command(["--port", "8010"]) == [sys.executable, "-m", "receptionist.server", "--port", "8010"]


async def test_a_change_that_loads_restarts_after_the_active_calls_end(project):
    calls = {"count": 1}
    restarts = []
    task = asyncio.create_task(reloader.watch(
        lambda: calls["count"], restart=lambda: restarts.append(True), check=lambda: True, project=project, interval=0.02,
    ))
    await asyncio.sleep(0.05)
    touch(project / "receptionist" / "server.py", "x = 2\n")
    await asyncio.sleep(0.2)
    assert restarts == []
    calls["count"] = 0
    await asyncio.wait_for(task, timeout=2)
    assert restarts == [True]


async def test_a_change_that_does_not_load_keeps_the_server(project):
    restarts = []
    checks = []

    def check():
        checks.append(True)
        return len(checks) > 1

    task = asyncio.create_task(reloader.watch(
        lambda: 0, restart=lambda: restarts.append(True), check=check, project=project, interval=0.02,
    ))
    await asyncio.sleep(0.05)
    touch(project / "receptionist" / "server.py", "x = (\n")
    await asyncio.sleep(0.2)
    assert checks == [True] and restarts == []
    # The next change loads, so the server restarts.
    touch(project / "receptionist" / "server.py", "x = 3\n")
    await asyncio.wait_for(task, timeout=2)
    assert restarts == [True]


async def test_the_check_reports_code_that_does_not_load(tmp_path):
    """new_code_loads runs "python -m receptionist.server --check" in the given folder."""
    package = tmp_path / "receptionist"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "server.py").write_text("this is not python\n")
    assert reloader.new_code_loads(tmp_path) is False
    (package / "server.py").write_text("import sys\nsys.exit(0)\n")
    assert reloader.new_code_loads(tmp_path) is True
