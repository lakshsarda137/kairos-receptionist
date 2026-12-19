"""Tests for receptionist/sector.py and for the sector folders in sectors/.

No test opens a source URL. No test sends a request over the network.
"""

from datetime import date
from pathlib import Path

import pytest

from receptionist.sector import (
    EMERGENCY_HEADING,
    SECTORS_FOLDER,
    SectorError,
    list_sectors,
    load_sector,
    load_sector_at_start,
    read_emergency_rules,
)
from receptionist.tools import load_tools
from receptionist.workflows import load_workflows

SECTOR_NAMES = ["dental", "physical_therapy", "primary_care"]

ONE_RULE = '''
[[rule]]
id = "breathing"
text = "When the caller has trouble breathing, tell the caller to call 911 now."

[[rule.source]]
title = "Breathing difficulty"
publisher = "MedlinePlus"
url = "https://medlineplus.gov/ency/article/003075.htm"
quote = "Someone completely stops breathing"
checked = 2026-12-14
'''


def write_rules(folder: Path, text: str) -> Path:
    path = folder / "emergency_rules.toml"
    path.write_text(text, encoding="utf-8")
    return path


def make_sector(sectors_folder: Path, name: str = "sample", rules: str = ONE_RULE) -> Path:
    """Create a sector folder with every required file in a temporary sectors folder."""
    folder = sectors_folder / name
    (folder / "prompts").mkdir(parents=True)
    (folder / "workflows").mkdir()
    (folder / "__init__.py").write_text("", encoding="utf-8")
    (folder / "adapter.py").write_text("def get_tools():\n    return []\n", encoding="utf-8")
    (folder / "greeting.md").write_text("Greet the caller now.", encoding="utf-8")
    (folder / "prompts" / "personality.md").write_text("# Personality\n\nYou are a receptionist.", encoding="utf-8")
    write_rules(folder, rules)
    return folder


# The real sectors.


def test_both_sectors_are_listed():
    assert list_sectors() == SECTOR_NAMES


@pytest.mark.parametrize("name", SECTOR_NAMES)
def test_each_sector_loads_with_its_tools_and_workflows(name):
    sector = load_sector(name)
    assert sector.folder == SECTORS_FOLDER / name
    assert sector.tool_adapter == f"sectors.{name}.adapter"
    tools = load_tools(sector.tool_adapter)
    workflows = load_workflows(sector.workflow_folder, tools)
    assert len(workflows) >= 4
    assert {"book_appointment", "reschedule_or_cancel", "office_questions", "pass_to_staff"} <= set(workflows.names())


def test_primary_care_has_the_refill_workflow_and_dental_has_none():
    primary_care = load_sector("primary_care")
    dental = load_sector("dental")
    assert "prescription_refill" in load_workflows(primary_care.workflow_folder, load_tools(primary_care.tool_adapter))
    assert "prescription_refill" not in load_workflows(dental.workflow_folder, load_tools(dental.tool_adapter))


@pytest.mark.parametrize("name", SECTOR_NAMES)
def test_every_emergency_rule_has_a_published_https_source(name):
    sector = load_sector(name)
    assert sector.emergency_rules
    for rule in sector.emergency_rules:
        assert rule.sources, rule.id
        for source in rule.sources:
            assert source.url.startswith("https://"), rule.id
            assert source.quote and source.title and source.publisher, rule.id


@pytest.mark.parametrize("name", SECTOR_NAMES)
def test_sector_instructions_end_with_every_emergency_rule(name):
    sector = load_sector(name)
    text = sector.instructions()
    assert EMERGENCY_HEADING in text
    for rule in sector.emergency_rules:
        assert " ".join(rule.text.split()) in text
    # The sources stay in the rule file. The instructions get the rule text only.
    assert "https://" not in text


def test_primary_care_files_name_no_dental_content():
    folder = SECTORS_FOLDER / "primary_care"
    for path in folder.rglob("*"):
        if path.is_file() and path.suffix in {".md", ".toml", ".json", ".py"}:
            text = path.read_text(encoding="utf-8").lower()
            assert "dental" not in text and "dentist" not in text and "tooth" not in text, path


# Loader checks.


def test_a_temporary_sector_loads(tmp_path):
    make_sector(tmp_path)
    sector = load_sector("sample", tmp_path)
    assert sector.tool_adapter == f"{tmp_path.name}.sample.adapter"
    assert [rule.id for rule in sector.emergency_rules] == ["breathing"]
    assert sector.emergency_rules[0].sources[0].checked == date(2026, 12, 14)


def test_an_unknown_sector_names_the_known_sectors(tmp_path):
    make_sector(tmp_path, "sample")
    with pytest.raises(SectorError) as caught:
        load_sector("veterinary", tmp_path)
    assert "SECTOR" in str(caught.value)
    assert "sample" in str(caught.value)


@pytest.mark.parametrize("name", ["Dental", "primary-care", "1dental", "", "../dental"])
def test_a_sector_name_outside_the_name_rule_is_rejected(tmp_path, name):
    with pytest.raises(SectorError):
        load_sector(name, tmp_path)


@pytest.mark.parametrize("missing", ["greeting.md", "emergency_rules.toml", "adapter.py", "__init__.py"])
def test_a_missing_sector_file_is_named_in_the_error(tmp_path, missing):
    folder = make_sector(tmp_path)
    (folder / missing).unlink()
    with pytest.raises(SectorError) as caught:
        load_sector("sample", tmp_path)
    assert missing in str(caught.value)


def test_an_unknown_sector_stops_the_server_with_a_message(tmp_path):
    with pytest.raises(SystemExit) as caught:
        load_sector_at_start("veterinary", tmp_path)
    assert str(caught.value).startswith("Sector error:")


# Emergency rule checks.


def test_a_rule_without_a_source_is_rejected(tmp_path):
    path = write_rules(tmp_path, '[[rule]]\nid = "breathing"\ntext = "Call 911."\n')
    with pytest.raises(SectorError) as caught:
        read_emergency_rules(path)
    assert "breathing" in str(caught.value)
    assert "source" in str(caught.value)


def test_a_source_without_a_url_is_rejected(tmp_path):
    path = write_rules(tmp_path, ONE_RULE.replace('url = "https://medlineplus.gov/ency/article/003075.htm"\n', ""))
    with pytest.raises(SectorError) as caught:
        read_emergency_rules(path)
    assert "url" in str(caught.value)


@pytest.mark.parametrize("url", ["http://medlineplus.gov/x", "medlineplus.gov/x", "https://", "https://a b"])
def test_a_source_url_that_is_not_https_is_rejected(tmp_path, url):
    path = write_rules(tmp_path, ONE_RULE.replace("https://medlineplus.gov/ency/article/003075.htm", url))
    with pytest.raises(SectorError):
        read_emergency_rules(path)


def test_a_checked_date_in_quotes_is_rejected(tmp_path):
    path = write_rules(tmp_path, ONE_RULE.replace("checked = 2026-12-14", 'checked = "2026-12-14"'))
    with pytest.raises(SectorError) as caught:
        read_emergency_rules(path)
    assert "checked" in str(caught.value)


def test_an_unknown_rule_field_is_rejected(tmp_path):
    path = write_rules(tmp_path, ONE_RULE.replace('id = "breathing"', 'id = "breathing"\nlink = "x"'))
    with pytest.raises(SectorError) as caught:
        read_emergency_rules(path)
    assert "link" in str(caught.value)


def test_two_rules_with_the_same_id_are_rejected(tmp_path):
    path = write_rules(tmp_path, ONE_RULE + ONE_RULE)
    with pytest.raises(SectorError) as caught:
        read_emergency_rules(path)
    assert "twice" in str(caught.value)


def test_a_file_with_no_rule_is_rejected(tmp_path):
    path = write_rules(tmp_path, "")
    with pytest.raises(SectorError):
        read_emergency_rules(path)


# The setting SECTOR selects the sector for the server, the tools and the workflows.


def test_current_sector_reads_the_sector_setting(monkeypatch, real_current_sector):
    from types import SimpleNamespace

    from receptionist import sector as sector_module

    monkeypatch.setattr(sector_module, "get_settings", lambda: SimpleNamespace(sector="primary_care"))
    assert real_current_sector().name == "primary_care"


def test_an_unknown_sector_setting_stops_the_program_with_the_known_sectors(monkeypatch, real_current_sector):
    from types import SimpleNamespace

    from receptionist import sector as sector_module

    monkeypatch.setattr(sector_module, "get_settings", lambda: SimpleNamespace(sector="dentl"))
    with pytest.raises(SystemExit) as stop:
        real_current_sector()
    assert str(stop.value).startswith("Sector error:")
    assert "dental" in str(stop.value) and "primary_care" in str(stop.value)


@pytest.mark.parametrize("name", SECTOR_NAMES)
def test_load_tools_and_load_workflows_use_the_current_sector(name, monkeypatch):
    from receptionist import sector as sector_module

    sector = load_sector(name)
    monkeypatch.setattr(sector_module, "current_sector", lambda: sector)
    workflows = load_workflows()
    assert sorted(workflows.names()) == sorted(path.stem for path in sector.workflow_folder.glob("*.toml"))
    assert load_tools().names() == load_tools(sector.tool_adapter).names()


@pytest.mark.parametrize("name", SECTOR_NAMES)
def test_no_sector_tool_has_the_task_argument(name):
    """The delegation runner adds the argument "task" to each tool of the first request."""
    from receptionist.listeners.delegation import TASK_ARGUMENT

    for tool in load_tools(load_sector(name).tool_adapter):
        assert TASK_ARGUMENT not in tool.parameters["properties"]


def test_the_session_config_has_the_greeting_and_the_prompts_of_the_sector():
    from receptionist.session import build_session_config

    dental = load_sector("dental")
    primary_care = load_sector("primary_care")
    dental_config = build_session_config("gpt-live-1.1", greeting_file=dental.greeting_file, sector_instructions=dental.instructions())
    care_config = build_session_config(
        "gpt-live-1.1", greeting_file=primary_care.greeting_file, sector_instructions=primary_care.instructions()
    )
    care_greeting = care_config["input"][0]["content"][0]["text"]
    assert "family medicine practice" in care_greeting
    assert "dental" not in care_greeting.lower()
    assert "dental office" in dental_config["input"][0]["content"][0]["text"]
    # The shared rules, then the sector prompts, then the sector emergency rules.
    assert "# Conversation rules" in care_config["instructions"]
    assert "family medicine practice" in care_config["instructions"]
    assert "dental" not in care_config["instructions"].lower()
    assert "dentist" not in care_config["instructions"].lower()
    assert care_config["instructions"].rstrip().endswith(primary_care.instructions().split(EMERGENCY_HEADING)[1].rstrip())
