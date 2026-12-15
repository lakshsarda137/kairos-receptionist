"""The tool adapter module of the dental sector.

The setting SECTOR=dental in .env makes load_tools() import sectors/dental/adapter.py.
get_tools() returns the eight office tools, connected to the dental sample data.
See receptionist/tools/loader.py for the adapter contract.
"""

from __future__ import annotations

from receptionist.tools import Tool
from receptionist.tools.office_store import office_tools
from sectors.dental.tools import STORE


def get_tools() -> list[Tool]:
    """Return the Tool records of the eight office tools of the dental sector."""
    return office_tools(STORE)
