"""Listener modules.

The server loads every module in this folder as a listener, except modules whose names
start with "_". receptionist/events.py lists the functions that a listener may define.
To add a listener, add a module to this folder. No other file changes.
"""

import importlib.util
import logging
import sys
from pathlib import Path
from types import ModuleType

log = logging.getLogger(__name__)

LISTENER_FOLDER = Path(__file__).resolve().parent


def load_listeners(folder: Path = LISTENER_FOLDER) -> list[ModuleType]:
    """Import every .py file in folder, in name order. Return the imported modules."""
    folder = Path(folder).resolve()
    if folder == LISTENER_FOLDER:
        package = __name__
    else:
        package = f"_listeners_{abs(hash(str(folder)))}"
    modules = []
    for path in sorted(folder.glob("*.py")):
        if path.name.startswith("_"):
            continue
        name = f"{package}.{path.stem}"
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        modules.append(module)
        log.info("Loaded listener %s", path.stem)
    return modules
