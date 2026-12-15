"""Restarts the server when a code, prompt, workflow or data file changes.

The server reads Python code, workflow files and sample data once, at start. A changed file
therefore takes effect only after a restart. The reloader checks the files every
CHECK_SECONDS seconds. After a change, the reloader does three steps:

1. The reloader runs "python -m receptionist.server --check" in a separate process. The check
   loads the settings, the listeners, the tools and the workflow files, and starts no server.
   When the check fails, the old server keeps running, and the log shows the error. The
   reloader tries again after the next change.
2. The reloader waits until no call is active, so a restart never ends a call.
3. The reloader replaces the server process with a new server process (os.execv). The new
   process gets the same command line arguments, the same environment and the same port.

The files of web/ are not watched: the server reads each page file at each request.
Files in folders named "tests" or "__pycache__" are not watched either.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterable

from receptionist.settings import PROJECT_FOLDER

log = logging.getLogger("receptionist.reloader")

CHECK_SECONDS = 1.0
WATCHED_FOLDERS = ("receptionist", "placeholder", "sectors", "prompts", "startup")
WATCHED_FILES = (".env",)
WATCHED_SUFFIXES = frozenset({".py", ".md", ".toml", ".json"})
SKIPPED_FOLDER_NAMES = frozenset({"tests", "__pycache__"})
# The longest time for the check process. A check that takes longer counts as failed.
CHECK_TIMEOUT_SECONDS = 60

Snapshot = dict[Path, tuple[int, int]]


def snapshot(project: Path = PROJECT_FOLDER) -> Snapshot:
    """Return the modification time and the size of each watched file."""
    files: Snapshot = {}
    paths: list[Path] = [project / name for name in WATCHED_FILES]
    for folder in WATCHED_FOLDERS:
        for path in (project / folder).rglob("*"):
            if path.suffix in WATCHED_SUFFIXES and not SKIPPED_FOLDER_NAMES.intersection(path.relative_to(project).parts):
                paths.append(path)
    for path in paths:
        try:
            status = path.stat()
        except OSError:
            continue
        files[path] = (status.st_mtime_ns, status.st_size)
    return files


def changed_files(before: Snapshot, after: Snapshot) -> list[Path]:
    """Return each file that was added, removed or changed, in name order."""
    return sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))


def restart_command(arguments: Iterable[str] | None = None) -> list[str]:
    """Return the command line of the new server process."""
    if arguments is None:
        arguments = sys.argv[1:]
    return [sys.executable, "-m", "receptionist.server", *arguments]


def new_code_loads(project: Path = PROJECT_FOLDER) -> bool:
    """Run the server check in a separate process. Return True when the new code loads without an error."""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "receptionist.server", "--check"], cwd=project,
            capture_output=True, text=True, timeout=CHECK_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        log.error("The check of the changed code took more than %s seconds. The server keeps the old code.", CHECK_TIMEOUT_SECONDS)
        return False
    if result.returncode != 0:
        output = (result.stderr or result.stdout).strip().splitlines()
        log.error("The changed code does not load. The server keeps the old code. Last lines of the error:\n%s",
                  "\n".join(output[-15:]))
        return False
    return True


async def watch(active_calls: Callable[[], int], *, restart: Callable[[], None] | None = None,
                check: Callable[[], bool] | None = None, project: Path = PROJECT_FOLDER,
                interval: float = CHECK_SECONDS) -> None:
    """Check the watched files every interval seconds. Restart the server after a change that loads.

    active_calls returns the number of active calls. Tests replace restart and check.
    """
    if restart is None:
        def restart() -> None:
            command = restart_command()
            log.info("Restarting the server: %s", " ".join(command))
            sys.stdout.flush()
            sys.stderr.flush()
            os.execv(command[0], command)
    if check is None:
        def check() -> bool:
            return new_code_loads(project)

    known = snapshot(project)
    while True:
        await asyncio.sleep(interval)
        current = snapshot(project)
        changed = changed_files(known, current)
        if not changed:
            continue
        known = current
        names = ", ".join(str(path.relative_to(project)) for path in changed[:10])
        log.info("Changed files: %s", names)
        if not await asyncio.to_thread(check):
            continue
        if active_calls():
            log.info("The server restarts after the active calls end.")
        while active_calls():
            await asyncio.sleep(interval)
        if snapshot(project) != known:
            # A file changed again during the check or the wait. The next round checks the newest files.
            continue
        restart()
        return
