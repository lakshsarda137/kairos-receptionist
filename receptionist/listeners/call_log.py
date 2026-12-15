"""Call log listener: writes one log file for each call.

PRD, Components 5 and Measurement 1. The log file has one JSON object on each line. Each
object is one record, with the server time when the server received or wrote the record:

    {"server_time_ms": 1797000000123.4, "record": "session_event", "event": {...}}
    {"server_time_ms": 1797000000150.0, "record": "audio_measurement", "measurement": {...}}

"server_time_ms" is milliseconds since 1 January 1970 from the server clock. The page
measurements keep their own page time in measurement["time_ms"]. The page and the
server run on the same computer, so the two clocks agree.

Other listeners write their own records with write_record(call, record_type, **fields).
delays.py writes the reply delay and the tool delay of each turn in this way.

The path of the log file is stored on the Call object, not in this module. The reason:
load_listeners() creates a new module object each time, so a module that imported
call_log earlier can hold a different module object. write_record() works with any
module object, because write_record() reads the path from the Call object.

Each record opens the file, appends one line and closes the file. A listener that runs
its on_call_end after this module can therefore still write to the file.
"""

import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path

from receptionist.settings import PROJECT_FOLDER, get_settings

log = logging.getLogger(__name__)

# The folder of the log files. Tests set this variable to a temporary folder.
# The environment variable RECEPTIONIST_LOG_FOLDER replaces the default folder.
LOG_FOLDER = Path(os.environ.get("RECEPTIONIST_LOG_FOLDER") or PROJECT_FOLDER / "saved_calls")

# The name of the attribute on the Call object that holds the path of the log file.
PATH_ATTRIBUTE = "call_log_path"

# Events whose "delta" field holds base64 audio. The log keeps the length of the audio text only.
AUDIO_EVENT_TYPES = ("session.output_audio.delta", "session.input_audio.append")


def _now_ms() -> float:
    return time.time() * 1000.0


def log_path(call) -> Path | None:
    """Return the path of the log file of the call, or None before on_call_start."""
    return getattr(call, PATH_ATTRIBUTE, None)


def write_record(call, record_type: str, **fields) -> bool:
    """Append one record to the log file of the call. Return False when the call has no log file."""
    path = log_path(call)
    if path is None:
        return False
    record = {"server_time_ms": _now_ms(), "record": record_type, **fields}
    try:
        with open(path, "a", encoding="utf-8") as file:
            file.write(json.dumps(record, default=str) + "\n")
    except OSError as error:
        log.error("Call %s: writing to the log file %s failed: %s", call.session_id, path, type(error).__name__)
        return False
    return True


def _file_name(session_id: str) -> str:
    # Only letters, digits, "_" and "-" stay in the name, so the file is always in LOG_FOLDER.
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", session_id)
    return f"{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}_{safe_id}.jsonl"


def _without_audio(event: dict) -> dict:
    if event.get("type") in AUDIO_EVENT_TYPES and isinstance(event.get("delta"), str):
        copy = {key: value for key, value in event.items() if key != "delta"}
        copy["delta_characters"] = len(event["delta"])
        return copy
    return event


async def on_call_start(call) -> None:
    folder = Path(LOG_FOLDER)
    path = folder / _file_name(call.session_id)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=True)
    except OSError as error:
        log.error("Call %s: the log file %s could not be created: %s", call.session_id, path, type(error).__name__)
        return
    setattr(call, PATH_ATTRIBUTE, path)
    write_record(
        call, "call_start", session_id=call.session_id, created_at_ms=getattr(call, "created_at_ms", None), sector=_sector_name()
    )
    log.info("Call %s: writing the call log to %s", call.session_id, path)


def _sector_name() -> str | None:
    """Return the value of the setting SECTOR. The replay reads the value to load the tools of the same sector.

    Return None when the settings cannot be read, so a settings error does not stop the call log.
    """
    try:
        return get_settings().sector
    except SystemExit:
        return None


async def on_session_event(call, event: dict) -> None:
    write_record(call, "session_event", event=_without_audio(event))


async def on_audio_measurement(call, measurement: dict) -> None:
    write_record(call, "audio_measurement", measurement=measurement)


async def on_call_end(call) -> None:
    write_record(call, "call_end")
