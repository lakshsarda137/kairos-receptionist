"""The sector record and the function that reads one sector folder at server start.

A sector is one kind of practice, for example "dental" or "primary_care".
Every file that is specific to a sector is in the folder sectors/<name>/.
The setting SECTOR in .env holds the sector name.

Sector folder layout
--------------------
sectors/<name>/
    __init__.py            Makes the folder a Python package, so the tool adapter module can be imported.
    adapter.py             The tool adapter module. See receptionist/tools/loader.py for the adapter contract.
    greeting.md            The startup message that asks GPT-Live to greet the caller.
    emergency_rules.toml   The emergency rules. Each rule names at least one published source with a URL.
    prompts/*.md           The sector part of the GPT-Live instructions, for example the personality.
    workflows/*.toml       The workflow files. See docs/workflow_format.md for the file format.
    data/                  The sample data that the sector tools read. The loader does not check data/.

Emergency rule file format
--------------------------
emergency_rules.toml has one [[rule]] table for each rule. Each rule has exactly these fields:

- id: 1 to 64 characters. The allowed characters are lowercase letters, digits and "_".
- text: the instruction that GPT-Live gets, in one or a few sentences.
- source: a list of [[rule.source]] tables. Each rule has at least one source.

Each [[rule.source]] table has exactly these fields:

- title: the title of the published page.
- publisher: the organization that published the page.
- url: the address of the page. The address must start with "https://".
- quote: the words on the page that support the rule, copied word for word.
- checked: the date when a person or a program last read the page, as a TOML date (YYYY-MM-DD).

The loader rejects an emergency rule that has no source, and a source that has no URL.
The loader does not open the URL. The test tests/test_sector.py checks the format only.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from datetime import date as Date
from functools import lru_cache
from pathlib import Path
from typing import Any

from receptionist.settings import PROJECT_FOLDER, get_settings

SECTORS_FOLDER = PROJECT_FOLDER / "sectors"
SETTING_NAME = "SECTOR"

GREETING_FILE = "greeting.md"
EMERGENCY_RULES_FILE = "emergency_rules.toml"
PROMPTS_FOLDER = "prompts"
WORKFLOWS_FOLDER = "workflows"
ADAPTER_FILE = "adapter.py"
PACKAGE_FILE = "__init__.py"

# A sector name is part of a Python import name, for example "sectors.primary_care.adapter".
# A Python import name cannot contain "-", so the sector name rule is stricter than the tool name rule.
SECTOR_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,63}")
RULE_ID_PATTERN = re.compile(r"[a-z0-9_]{1,64}")
RULE_FIELDS = ("id", "text", "source")
SOURCE_FIELDS = ("title", "publisher", "url", "quote", "checked")

EMERGENCY_HEADING = "# Emergencies"


class SectorError(Exception):
    """A sector folder or a sector file does not follow the sector folder layout."""


@dataclass(frozen=True)
class Source:
    """One published page that supports an emergency rule."""

    title: str
    publisher: str
    url: str
    quote: str
    checked: Date


@dataclass(frozen=True)
class EmergencyRule:
    """One emergency rule: an ID, the instruction text for GPT-Live and the published sources."""

    id: str
    text: str
    sources: tuple[Source, ...]


@dataclass(frozen=True)
class Sector:
    """The paths and the import name of one sector, and the emergency rules of the sector."""

    name: str
    folder: Path
    greeting_file: Path
    prompts_dir: Path
    workflow_folder: Path
    tool_adapter: str
    emergency_rules: tuple[EmergencyRule, ...]

    def instructions(self) -> str:
        """Return the sector part of the GPT-Live instructions.

        The text is every .md file in the sector prompts folder, in name order, then the emergency rules.
        """
        parts = [path.read_text(encoding="utf-8").strip() for path in sorted(self.prompts_dir.glob("*.md"))]
        parts.append(render_emergency_rules(self.emergency_rules))
        return "\n\n".join(part for part in parts if part)


def list_sectors(sectors_folder: Path = SECTORS_FOLDER) -> list[str]:
    """Return the name of each subfolder of the sectors folder that has an adapter.py file, in name order."""
    sectors_folder = Path(sectors_folder)
    if not sectors_folder.is_dir():
        return []
    return sorted(path.name for path in sectors_folder.iterdir() if (path / ADAPTER_FILE).is_file())


def load_sector(name: str, sectors_folder: Path = SECTORS_FOLDER) -> Sector:
    """Check the folder of the named sector and return the Sector record.

    The tool adapter import name is "<sectors folder name>.<sector name>.adapter".
    The parent folder of the sectors folder must be on the Python import path. The project folder is on the path.
    Raises SectorError with the sector name, the folder or the file when a check fails.
    """
    sectors_folder = Path(sectors_folder)
    if not isinstance(name, str) or not SECTOR_NAME_PATTERN.fullmatch(name):
        raise SectorError(
            f"The sector name '{name}' is not accepted. A sector name starts with a lowercase letter and has "
            f"1 to 64 characters. The allowed characters are lowercase letters, digits and '_'. "
            f"Check the value of {SETTING_NAME} in .env."
        )
    folder = sectors_folder / name
    if not folder.is_dir():
        known = ", ".join(list_sectors(sectors_folder)) or "(none)"
        raise SectorError(
            f"The sector folder {folder} does not exist. Check the value of {SETTING_NAME} in .env. "
            f"The known sectors are: {known}."
        )

    for file_name in (PACKAGE_FILE, ADAPTER_FILE, GREETING_FILE, EMERGENCY_RULES_FILE):
        if not (folder / file_name).is_file():
            raise SectorError(f"The sector folder {folder} has no file {file_name}. Each sector needs {file_name}.")
    for folder_name in (PROMPTS_FOLDER, WORKFLOWS_FOLDER):
        if not (folder / folder_name).is_dir():
            raise SectorError(
                f"The sector folder {folder} has no folder {folder_name}/. Each sector needs {folder_name}/."
            )
    if not any((folder / PROMPTS_FOLDER).glob("*.md")):
        raise SectorError(f"The folder {folder / PROMPTS_FOLDER} has no .md file. Each sector needs at least one prompt file.")

    greeting = (folder / GREETING_FILE).read_text(encoding="utf-8").strip()
    if not greeting:
        raise SectorError(f"The greeting file {folder / GREETING_FILE} is empty.")

    return Sector(
        name=name,
        folder=folder,
        greeting_file=folder / GREETING_FILE,
        prompts_dir=folder / PROMPTS_FOLDER,
        workflow_folder=folder / WORKFLOWS_FOLDER,
        tool_adapter=f"{sectors_folder.name}.{name}.adapter",
        emergency_rules=read_emergency_rules(folder / EMERGENCY_RULES_FILE),
    )


def load_sector_at_start(name: str, sectors_folder: Path = SECTORS_FOLDER) -> Sector:
    """Return the Sector record from load_sector(). A SectorError stops the program with a message."""
    try:
        return load_sector(name, sectors_folder)
    except SectorError as error:
        raise SystemExit(f"Sector error: {error}") from None


def current_sector() -> Sector:
    """Return the Sector record of the sector in the setting SECTOR. A SectorError stops the program with a message.

    load_tools(), load_workflows() and the server call current_sector(). A test or a script can replace
    current_sector in this module with monkeypatch to choose a sector without a change to .env.
    """
    return _sector_by_name(get_settings().sector)


@lru_cache(maxsize=None)
def _sector_by_name(name: str) -> Sector:
    """Return the Sector record of the named sector. The folder is checked once for each name."""
    return load_sector_at_start(name)


def read_emergency_rules(path: Path) -> tuple[EmergencyRule, ...]:
    """Read the emergency rule file and check each rule and each source. Raises SectorError with the file path."""
    path = Path(path)
    try:
        data = tomllib.loads(path.read_bytes().decode("utf-8"))
    except UnicodeDecodeError:
        raise SectorError(f"The emergency rule file {path} is not UTF-8 text.") from None
    except tomllib.TOMLDecodeError as error:
        raise SectorError(f"The emergency rule file {path} is not valid TOML: {error}") from error

    unknown = [key for key in data if key != "rule"]
    if unknown:
        raise SectorError(
            f"The emergency rule file {path} has the unknown table '{unknown[0]}'. The file accepts only [[rule]] tables."
        )
    items = data.get("rule")
    if not isinstance(items, list) or not items:
        raise SectorError(f"The emergency rule file {path} has no [[rule]] table. Each sector needs at least one emergency rule.")

    rules: list[EmergencyRule] = []
    seen: set[str] = set()
    for position, item in enumerate(items, start=1):
        rule = _check_rule(path, position, item)
        if rule.id in seen:
            raise SectorError(f"The emergency rule file {path} has the rule ID '{rule.id}' twice. Each rule ID must be unique.")
        seen.add(rule.id)
        rules.append(rule)
    return tuple(rules)


def render_emergency_rules(rules: tuple[EmergencyRule, ...]) -> str:
    """Return the emergency rules as a Markdown section for the GPT-Live instructions.

    The section holds the rule text only. The sources stay in the rule file, so the instructions stay short.
    """
    if not rules:
        return ""
    lines = [EMERGENCY_HEADING, ""]
    lines.extend(f"- {' '.join(rule.text.split())}" for rule in rules)
    return "\n".join(lines)


def _check_rule(path: Path, position: int, item: Any) -> EmergencyRule:
    where = f"Rule {position} in the emergency rule file {path}"
    if not isinstance(item, dict):
        raise SectorError(f"{where} is not a table.")
    unknown = [key for key in item if key not in RULE_FIELDS]
    if unknown:
        raise SectorError(f"{where} has the unknown field '{unknown[0]}'. The accepted fields are: {', '.join(RULE_FIELDS)}.")

    rule_id = item.get("id")
    if not isinstance(rule_id, str) or not RULE_ID_PATTERN.fullmatch(rule_id):
        raise SectorError(
            f"{where} has no accepted 'id'. A rule ID has 1 to 64 characters: lowercase letters, digits and '_'."
        )
    where = f"The rule '{rule_id}' in the emergency rule file {path}"

    text = item.get("text")
    if not isinstance(text, str) or not text.strip():
        raise SectorError(f"{where} has no 'text'. Each rule needs the instruction text for GPT-Live.")

    sources = item.get("source")
    if not isinstance(sources, list) or not sources:
        raise SectorError(
            f"{where} has no source. Each emergency rule needs at least one [[rule.source]] table with a published URL."
        )
    return EmergencyRule(
        id=rule_id,
        text=text.strip(),
        sources=tuple(_check_source(where, number, source) for number, source in enumerate(sources, start=1)),
    )


def _check_source(where: str, number: int, item: Any) -> Source:
    where = f"Source {number} of {where[0].lower()}{where[1:]}"
    if not isinstance(item, dict):
        raise SectorError(f"{where} is not a table.")
    unknown = [key for key in item if key not in SOURCE_FIELDS]
    if unknown:
        raise SectorError(f"{where} has the unknown field '{unknown[0]}'. The accepted fields are: {', '.join(SOURCE_FIELDS)}.")
    for field_name in ("title", "publisher", "url", "quote"):
        value = item.get(field_name)
        if not isinstance(value, str) or not value.strip():
            raise SectorError(f"{where} has no '{field_name}'. Each source needs a title, a publisher, a URL and a quote.")
    url = item["url"].strip()
    if not url.startswith("https://") or len(url) <= len("https://") or any(character.isspace() for character in url):
        raise SectorError(f"{where} has the URL '{url}'. A source URL must start with 'https://' and contain no spaces.")
    checked = item.get("checked")
    if not isinstance(checked, Date):
        raise SectorError(f"{where} has no 'checked' date. Write the date as checked = YYYY-MM-DD, without quotes.")
    return Source(
        title=item["title"].strip(),
        publisher=item["publisher"].strip(),
        url=url,
        quote=item["quote"].strip(),
        checked=checked,
    )
