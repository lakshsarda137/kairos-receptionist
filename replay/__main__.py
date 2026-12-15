"""Command line: replay each saved call in a folder, or one saved call file, and print the report.

    uv run python -m replay saved_calls/
    uv run python -m replay saved_calls/2026-12-14_14-19-21_live_u2_example.jsonl --speed 20

The exit status is 0 when no replay has a problem, and 1 otherwise.
"""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from replay.runner import DEFAULT_MAX_GAP_SECONDS, DEFAULT_SPEED, replay_call


def saved_call_files(target: Path) -> list[Path]:
    """Return the .jsonl files in the folder, in name order, or the one file."""
    if target.is_dir():
        return sorted(target.glob("*.jsonl"))
    return [target]


async def _main(arguments: argparse.Namespace) -> int:
    files = saved_call_files(Path(arguments.target))
    if not files:
        print(f"{arguments.target} has no .jsonl file.")
        return 1
    failed = 0
    for path in files:
        report = await replay_call(path, speed=arguments.speed, max_gap_seconds=arguments.max_gap)
        print(report.summary())
        print()
        failed += bool(report.problems)
    print(f"{len(files) - failed} of {len(files)} saved calls replayed with no problem.")
    return 1 if failed else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Replay saved calls with no network connection.")
    parser.add_argument("target", help="a folder of saved call logs (.jsonl), or one log file")
    parser.add_argument("--speed", type=float, default=DEFAULT_SPEED, help="divide each saved wait by this number")
    parser.add_argument("--max-gap", type=float, default=DEFAULT_MAX_GAP_SECONDS, help="the longest wait between two inputs, in seconds")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    sys.exit(asyncio.run(_main(parser.parse_args())))


if __name__ == "__main__":
    main()
