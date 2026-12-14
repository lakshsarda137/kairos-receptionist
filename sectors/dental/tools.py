"""The tool store of the dental sector.

STORE holds the dental sample data from sectors/dental/data/ in memory.
The tool functions are in receptionist/tools/office_store.py. The functions are the same for every sector.
sectors/dental/tools.py contains no office fact. Every office fact is in sectors/dental/data/.
"""

from __future__ import annotations

from pathlib import Path

from receptionist.tools.office_store import OfficeStore

DATA_FOLDER = Path(__file__).resolve().parent / "data"

STORE = OfficeStore(DATA_FOLDER)
