"""Latency numbers from call logs: the number of turns, the median and the slowest time for each kind of turn.

Run from the project folder. No API call happens.

  uv run python scripted_calls/latency.py LOG [LOG ...]

LOG is a call log file, or a folder with call log files.

The time of a turn is "answer_ms" in the last turn_delay record of the turn: the time from the caller's last word to the
start of the answer (receptionist/listeners/delays.py). The kind of a turn comes from the delegations of the turn:
- alone:    the turn has no delegation. GPT-Live answered without the backend model.
- read:     the delegations only looked up data.
- question: a delegation stored a change. The answer reads the details and asks the caller for the yes.
- change:   a delegation made the change after the yes. The answer confirms the change.
- repeated: the reply of the caller was no clear yes, so the answer asks for the yes again.
- no tool:  the delegations ran no tool.

Some turns have no time, for example when the receptionist spoke without a pause from "One moment" into the answer.
The program counts and prints the turns without a time, and leaves these turns out of the median.
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path
from typing import Iterable

KINDS = {
    "alone": "GPT-Live answers alone",
    "read": "Read tool",
    "question": "Write, until GPT-Live reads the details",
    "change": "Write, from the caller's agreement to the confirmation",
    "repeated": "Write, the question for the yes again",
    "no tool": "Backend request without a tool",
}
# The record types that the program reads. Every other line is skipped before the JSON text is parsed.
RECORD_TYPES = ("turn_delay", "tool_delay", "delegation_write", "delegation_tool")


def read_turns(path: Path) -> list[dict]:
    """Return one dict for each turn of the call: turn, kind and answer_ms. answer_ms is None for a turn without a time."""
    answers: dict[int, float | None] = {}
    turn_of: dict[str, int] = {}
    actions: dict[str, set[str]] = {}
    with open(path, encoding="utf-8") as file:
        for line in file:
            if not any(f'"{name}"' in line[:120] for name in RECORD_TYPES):
                continue
            record = json.loads(line)
            if record["record"] == "turn_delay":
                # A later record of the same turn replaces the earlier record.
                answers[record["turn"]] = record["answer_ms"]
            elif record["record"] == "tool_delay":
                if record.get("turn") is not None:
                    turn_of[record["delegation_id"]] = record["turn"]
            elif record["record"] == "delegation_write":
                actions.setdefault(record["delegation_id"], set()).add(record["action"])
            elif record["record"] == "delegation_tool":
                actions.setdefault(record["delegation_id"], set()).add("read")
    turns = []
    for number, answer_ms in sorted(answers.items()):
        delegations = [delegation_id for delegation_id, turn in turn_of.items() if turn == number]
        done = set().union(*(actions.get(delegation_id, set()) for delegation_id in delegations))
        if not delegations:
            kind = "alone"
        else:
            kind = next(
                (kind for action, kind in (("ran", "change"), ("stored", "question"), ("waiting", "repeated"), ("read", "read")) if action in done),
                "no tool",
            )
        turns.append({"turn": number, "kind": kind, "answer_ms": answer_ms})
    return turns


def summary(turns: Iterable[dict]) -> list[dict]:
    """Return one row for each kind of turn that occurs: the count, the count without a time, the median and the slowest time."""
    turns = list(turns)
    rows = []
    for kind, label in KINDS.items():
        of_kind = [turn for turn in turns if turn["kind"] == kind]
        if not of_kind:
            continue
        times = [turn["answer_ms"] for turn in of_kind if turn["answer_ms"] is not None]
        rows.append({
            "label": label, "turns": len(times), "without_time": len(of_kind) - len(times),
            "median_ms": statistics.median(times) if times else None, "slowest_ms": max(times) if times else None,
        })
    return rows


def seconds(value_ms: float | None) -> str:
    return "none" if value_ms is None else f"{value_ms / 1000:.1f} s"


def log_files(names: Iterable[str]) -> list[Path]:
    files: list[Path] = []
    for name in names:
        path = Path(name)
        files += sorted(path.glob("*.jsonl")) if path.is_dir() else [path]
    return files


def main(names: list[str]) -> int:
    files = log_files(names)
    if not files:
        print(__doc__)
        return 1
    every_turn = []
    for path in files:
        turns = read_turns(path)
        every_turn += turns
        print(f"{path.name}: " + ", ".join(f"{turn['kind']} {seconds(turn['answer_ms'])}" for turn in turns))
    print(f"\nCalls: {len(files)}\n")
    print("| Kind of turn | Turns | Median | Slowest | Turns without a time |")
    print("|---|---:|---:|---:|---:|")
    for row in summary(every_turn):
        print(f"| {row['label']} | {row['turns']} | {seconds(row['median_ms'])} | {seconds(row['slowest_ms'])} | {row['without_time']} |")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
