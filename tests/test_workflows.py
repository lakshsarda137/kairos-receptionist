"""Tests for receptionist/workflows.py.

Each test writes workflow files into a temporary folder from pytest.
Each test builds a ToolSet from the Tool records in this file, so no test needs a .env file.
No test sends a request over the network.
"""

import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from receptionist import workflows as workflows_module
from receptionist.settings import PROJECT_FOLDER
from receptionist.tools import READ, WRITE, Tool, ToolSet
from receptionist.workflows import (
    MAX_PROMPT_CHARACTERS,
    UnknownWorkflowError,
    WorkflowError,
    load_workflows,
    load_workflows_at_start,
    read_workflow_file,
)

EMPTY_SCHEMA = {"type": "object", "properties": {}}


def _tool(name: str, access: str = READ) -> Tool:
    """Return a Tool record whose function returns the tool name."""
    return Tool(
        name=name,
        description=f"A test tool named {name}.",
        parameters=EMPTY_SCHEMA,
        access=access,
        function=lambda: name,
    )


TEST_TOOLS = ToolSet(
    [
        _tool("check_hours"),
        _tool("find_open_slots"),
        _tool("book_appointment", WRITE),
        _tool("cancel_appointment", WRITE),
    ]
)

BOOKING_FILE = """
name = "book_appointment"
prompt = '''
Book one appointment for the caller.
Ask for the caller's name and a preferred day.
'''
tools = ["find_open_slots", "book_appointment"]
"""

OFFICE_QUESTIONS_FILE = """
name = "office_questions"
prompt = "Answer questions about the office. Read every office fact from a tool."
tools = ["check_hours"]
"""


def _write(folder: Path, file_name: str, text: str) -> Path:
    """Write one workflow file into the folder and return the path of the file."""
    path = folder / file_name
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


@pytest.fixture
def workflow_folder(tmp_path: Path) -> Path:
    """Return a temporary folder with two workflow files."""
    folder = tmp_path / "workflows"
    folder.mkdir()
    _write(folder, "book.toml", BOOKING_FILE)
    _write(folder, "office.toml", OFFICE_QUESTIONS_FILE)
    return folder


# Loading and selecting a workflow


def test_loader_reads_every_workflow_file(workflow_folder):
    workflows = load_workflows(workflow_folder, TEST_TOOLS)
    assert workflows.names() == ["book_appointment", "office_questions"]
    assert len(workflows) == 2
    assert "office_questions" in workflows


def test_select_returns_the_prompt_and_only_the_tools_of_the_workflow(workflow_folder):
    workflows = load_workflows(workflow_folder, TEST_TOOLS)
    selected = workflows.select("book_appointment")
    assert selected.name == "book_appointment"
    assert selected.prompt == "Book one appointment for the caller.\nAsk for the caller's name and a preferred day."
    assert isinstance(selected.tools, ToolSet)
    assert selected.tools.names() == ["find_open_slots", "book_appointment"]
    assert "check_hours" not in selected.tools
    assert "cancel_appointment" not in selected.tools


def test_selected_tools_are_the_same_tool_records(workflow_folder):
    workflows = load_workflows(workflow_folder, TEST_TOOLS)
    selected = workflows.select("office_questions")
    assert selected.tools.get("check_hours") is TEST_TOOLS.get("check_hours")


def test_adding_a_workflow_file_adds_a_workflow_with_no_python_change(workflow_folder):
    before = load_workflows(workflow_folder, TEST_TOOLS)
    assert "cancel_or_reschedule" not in before

    _write(
        workflow_folder,
        "cancel.toml",
        """
        name = "cancel_or_reschedule"
        prompt = "Cancel or move one appointment. Confirm the change with the caller first."
        tools = ["find_open_slots", "cancel_appointment", "book_appointment"]
        """,
    )

    after = load_workflows(workflow_folder, TEST_TOOLS)
    selected = after.select("cancel_or_reschedule")
    assert selected.prompt == "Cancel or move one appointment. Confirm the change with the caller first."
    assert selected.tools.names() == ["find_open_slots", "cancel_appointment", "book_appointment"]
    assert after.names() == ["book_appointment", "cancel_or_reschedule", "office_questions"]


def test_a_workflow_with_an_empty_tool_list_gets_an_empty_tool_set(workflow_folder):
    _write(
        workflow_folder,
        "staff.toml",
        """
        name = "pass_to_staff"
        prompt = "Write a short summary of the call for the staff."
        tools = []
        """,
    )
    selected = load_workflows(workflow_folder, TEST_TOOLS).select("pass_to_staff")
    assert len(selected.tools) == 0


def test_files_without_the_toml_extension_are_skipped(workflow_folder):
    (workflow_folder / "README.md").write_text("Notes for people.", encoding="utf-8")
    (workflow_folder / ".DS_Store").write_bytes(b"\x00\x01")
    (workflow_folder / "drafts").mkdir()
    _write(workflow_folder / "drafts", "draft.toml", 'name = "draft"\nprompt = "x"\ntools = []\n')
    workflows = load_workflows(workflow_folder, TEST_TOOLS)
    assert workflows.names() == ["book_appointment", "office_questions"]


def test_select_with_an_unknown_workflow_name_raises_an_error_with_the_known_names(workflow_folder):
    workflows = load_workflows(workflow_folder, TEST_TOOLS)
    with pytest.raises(UnknownWorkflowError) as caught:
        workflows.select("refill_prescription")
    message = str(caught.value)
    assert "refill_prescription" in message
    assert "book_appointment" in message
    assert "office_questions" in message


def test_read_workflow_file_returns_the_three_fields(workflow_folder):
    workflow = read_workflow_file(workflow_folder / "office.toml")
    assert workflow.name == "office_questions"
    assert workflow.tool_names == ("check_hours",)
    assert workflow.source == workflow_folder / "office.toml"


# Default folder and default tools


def test_default_folder_comes_from_the_workflow_folder_setting(workflow_folder, monkeypatch):
    monkeypatch.setattr(
        workflows_module, "get_settings", lambda: SimpleNamespace(workflow_folder=str(workflow_folder))
    )
    workflows = load_workflows(tools=TEST_TOOLS)
    assert workflows.names() == ["book_appointment", "office_questions"]


def test_a_relative_folder_is_read_from_the_project_folder(monkeypatch):
    monkeypatch.setattr(
        workflows_module, "get_settings", lambda: SimpleNamespace(workflow_folder="no_such_folder_for_tests")
    )
    with pytest.raises(WorkflowError) as caught:
        load_workflows(tools=TEST_TOOLS)
    assert str(PROJECT_FOLDER / "no_such_folder_for_tests") in str(caught.value)


def test_default_tools_come_from_load_tools(workflow_folder, monkeypatch):
    monkeypatch.setattr(workflows_module, "load_tools", lambda: TEST_TOOLS)
    workflows = load_workflows(workflow_folder)
    assert workflows.select("office_questions").tools.names() == ["check_hours"]


# A file that names an unknown tool


def test_unknown_tool_raises_an_error_that_names_the_tool_and_the_file(workflow_folder):
    path = _write(
        workflow_folder,
        "refill.toml",
        """
        name = "refill"
        prompt = "Order a refill."
        tools = ["check_hours", "order_refill"]
        """,
    )
    with pytest.raises(WorkflowError) as caught:
        load_workflows(workflow_folder, TEST_TOOLS)
    message = str(caught.value)
    assert "'order_refill'" in message
    assert str(path) in message
    assert "check_hours" in message  # The message lists the loaded tools.


def test_unknown_tool_stops_the_server_with_a_message_that_names_the_tool(workflow_folder):
    _write(
        workflow_folder,
        "refill.toml",
        """
        name = "refill"
        prompt = "Order a refill."
        tools = ["order_refill"]
        """,
    )
    with pytest.raises(SystemExit) as caught:
        load_workflows_at_start(workflow_folder, TEST_TOOLS)
    message = str(caught.value.code)
    assert message.startswith("Workflow error: ")
    assert "'order_refill'" in message
    assert "refill.toml" in message


def test_load_workflows_at_start_returns_the_workflows_when_every_file_is_correct(workflow_folder):
    workflows = load_workflows_at_start(workflow_folder, TEST_TOOLS)
    assert workflows.names() == ["book_appointment", "office_questions"]


# Errors in the folder


def test_missing_folder_raises_an_error_that_names_the_folder(tmp_path):
    folder = tmp_path / "missing"
    with pytest.raises(WorkflowError) as caught:
        load_workflows(folder, TEST_TOOLS)
    assert str(folder) in str(caught.value)
    assert "WORKFLOW_FOLDER" in str(caught.value)


def test_a_file_in_place_of_the_folder_raises_an_error(tmp_path):
    path = tmp_path / "workflows"
    path.write_text("not a folder", encoding="utf-8")
    with pytest.raises(WorkflowError) as caught:
        load_workflows(path, TEST_TOOLS)
    assert str(path) in str(caught.value)


def test_empty_folder_raises_an_error_that_names_the_folder(tmp_path):
    folder = tmp_path / "workflows"
    folder.mkdir()
    (folder / "README.md").write_text("No workflow files here.", encoding="utf-8")
    with pytest.raises(WorkflowError) as caught:
        load_workflows(folder, TEST_TOOLS)
    assert str(folder) in str(caught.value)
    assert ".toml" in str(caught.value)


def test_two_files_with_the_same_workflow_name_raise_an_error_that_names_both_files(workflow_folder):
    copy_path = _write(workflow_folder, "book_copy.toml", BOOKING_FILE)
    with pytest.raises(WorkflowError) as caught:
        load_workflows(workflow_folder, TEST_TOOLS)
    message = str(caught.value)
    assert "'book_appointment'" in message
    assert str(workflow_folder / "book.toml") in message
    assert str(copy_path) in message


# Errors in one file


@pytest.mark.parametrize("missing_field", ["name", "prompt", "tools"])
def test_a_missing_field_raises_an_error_that_names_the_field_and_the_file(workflow_folder, missing_field):
    fields = {
        "name": 'name = "refill"',
        "prompt": 'prompt = "Order a refill."',
        "tools": 'tools = ["check_hours"]',
    }
    del fields[missing_field]
    path = _write(workflow_folder, "refill.toml", "\n".join(fields.values()) + "\n")
    with pytest.raises(WorkflowError) as caught:
        load_workflows(workflow_folder, TEST_TOOLS)
    message = str(caught.value)
    assert f"'{missing_field}'" in message
    assert str(path) in message


@pytest.mark.parametrize(
    ("text", "expected_words"),
    [
        ('name = ""\nprompt = "x"\ntools = []\n', "'name'"),
        ('name = "two words"\nprompt = "x"\ntools = []\n', "two words"),
        ('name = 5\nprompt = "x"\ntools = []\n', "'name'"),
        ('name = "a"\nprompt = "   "\ntools = []\n', "'prompt'"),
        ('name = "a"\nprompt = 5\ntools = []\n', "'prompt'"),
        ('name = "a"\nprompt = "x"\ntools = "check_hours"\n', "'tools'"),
        ('name = "a"\nprompt = "x"\ntools = [5]\n', "'tools'"),
        ('name = "a"\nprompt = "x"\ntools = ["check_hours", "check_hours"]\n', "'check_hours'"),
        ('name = "a"\nprompt = "x"\ntools = []\ntool = ["check_hours"]\n', "'tool'"),
    ],
)
def test_a_wrong_field_raises_an_error_that_names_the_file(workflow_folder, text, expected_words):
    path = _write(workflow_folder, "wrong.toml", text)
    with pytest.raises(WorkflowError) as caught:
        load_workflows(workflow_folder, TEST_TOOLS)
    message = str(caught.value)
    assert expected_words in message
    assert str(path) in message


def test_a_prompt_over_the_length_limit_raises_an_error(workflow_folder):
    long_prompt = "x" * (MAX_PROMPT_CHARACTERS + 1)
    path = _write(workflow_folder, "long.toml", f'name = "long"\nprompt = "{long_prompt}"\ntools = []\n')
    with pytest.raises(WorkflowError) as caught:
        load_workflows(workflow_folder, TEST_TOOLS)
    assert str(MAX_PROMPT_CHARACTERS) in str(caught.value)
    assert str(path) in str(caught.value)


def test_a_toml_syntax_error_raises_an_error_that_names_the_file(workflow_folder):
    path = _write(workflow_folder, "broken.toml", 'name = "broken\nprompt = "x"\n')
    with pytest.raises(WorkflowError) as caught:
        load_workflows(workflow_folder, TEST_TOOLS)
    assert str(path) in str(caught.value)


def test_a_file_that_is_not_utf8_raises_an_error_that_names_the_file(workflow_folder):
    path = workflow_folder / "binary.toml"
    path.write_bytes(b'name = "\xff\xfe"\n')
    with pytest.raises(WorkflowError) as caught:
        load_workflows(workflow_folder, TEST_TOOLS)
    assert str(path) in str(caught.value)
    assert "UTF-8" in str(caught.value)
