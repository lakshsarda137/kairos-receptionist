"""The workflow record and the function that reads the workflow files at server start.

The server calls load_workflows_at_start() once. The server then calls WorkflowSet.select()
for each backend request. See docs/workflow_format.md for the file format.

Workflow file format
--------------------
Each workflow is one TOML file with the extension ".toml" in the workflow folder.
The default folder is sectors/<sector>/workflows/. The setting SECTOR in .env names the sector.
A relative folder path starts at the project folder.
Each workflow file has exactly three fields:

- name: the workflow name. 1 to 64 characters. The allowed characters are letters, digits, "_" and "-".
- prompt: the instructions that the backend model gets for the workflow. At most MAX_PROMPT_CHARACTERS characters.
- tools: a list of tool names. Each tool name must match a Tool record from load_tools().

The loader reads only files with the extension ".toml". The loader skips other files and subfolders.
The loader reads the files in file name order.

PRD rules
---------
Separation rule 2: "Adding a workflow means adding a file. No workflow step is written in Python code."
Latency requirement 4: "The backend model gets a short prompt and only the tools of the current workflow."
The loader checks every file at server start. The loader also builds the tool subset of each workflow
at server start, so WorkflowSet.select() does only one dict lookup for each request.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator

from receptionist import sector as sector_module
from receptionist.settings import PROJECT_FOLDER
from receptionist.tools import ToolSet, load_tools
from receptionist.tools.loader import NAME_PATTERN

FILE_EXTENSION = ".toml"
FIELDS = ("name", "prompt", "tools")
MAX_PROMPT_CHARACTERS = 2000
SETTING_NAME = "SECTOR"


class WorkflowError(Exception):
    """A workflow file or the workflow folder does not follow the workflow file format."""


class UnknownWorkflowError(LookupError):
    """A workflow name does not match any loaded workflow."""

    def __str__(self) -> str:
        # LookupError puts quotes around the message. The message is returned without quotes.
        return str(self.args[0]) if self.args else ""


@dataclass(frozen=True)
class Workflow:
    """One workflow file: a name, a prompt, the tool names and the path of the file."""

    name: str
    prompt: str
    tool_names: tuple[str, ...]
    source: Path


@dataclass(frozen=True)
class SelectedWorkflow:
    """The prompt and the tools that the backend model gets for one workflow."""

    name: str
    prompt: str
    tools: ToolSet


class WorkflowSet:
    """The loaded workflows, with the tool subset of each workflow."""

    def __init__(self, workflows: Iterable[Workflow], tools: ToolSet) -> None:
        self._selected: dict[str, SelectedWorkflow] = {}
        self._sources: dict[str, Path] = {}
        for workflow in workflows:
            if workflow.name in self._selected:
                raise WorkflowError(
                    f"Two workflow files have the workflow name '{workflow.name}': "
                    f"{self._sources[workflow.name]} and {workflow.source}. Each workflow name must be unique."
                )
            for tool_name in workflow.tool_names:
                if tool_name not in tools:
                    raise WorkflowError(
                        f"The workflow file {workflow.source} names the tool '{tool_name}'. "
                        f"No loaded tool has the name '{tool_name}'. "
                        f"The loaded tools are: {', '.join(tools.names()) or '(none)'}."
                    )
            self._sources[workflow.name] = workflow.source
            self._selected[workflow.name] = SelectedWorkflow(
                name=workflow.name,
                prompt=workflow.prompt,
                tools=tools.subset(workflow.tool_names),
            )

    def __iter__(self) -> Iterator[SelectedWorkflow]:
        return iter(self._selected.values())

    def __len__(self) -> int:
        return len(self._selected)

    def __contains__(self, name: object) -> bool:
        return name in self._selected

    def __repr__(self) -> str:
        return f"WorkflowSet({self.names()!r})"

    def names(self) -> list[str]:
        """Return the workflow names in file name order."""
        return list(self._selected)

    def select(self, name: str) -> SelectedWorkflow:
        """Return the prompt and only the tools of the named workflow.

        Raises UnknownWorkflowError for an unknown workflow name.
        """
        try:
            return self._selected[name]
        except KeyError:
            raise UnknownWorkflowError(
                f"No workflow has the name '{name}'. The loaded workflows are: {', '.join(self._selected) or '(none)'}."
            ) from None


def read_workflow_file(path: Path) -> Workflow:
    """Read one workflow file and check the three fields. Raises WorkflowError with the file path."""
    path = Path(path)
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise WorkflowError(f"The workflow file {path} is not UTF-8 text. Save the file as UTF-8.") from None
    except OSError as error:
        raise WorkflowError(f"Python cannot read the workflow file {path}: {error}") from error

    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise WorkflowError(f"The workflow file {path} is not valid TOML: {error}") from error

    unknown = [key for key in data if key not in FIELDS]
    if unknown:
        raise WorkflowError(
            f"The workflow file {path} has the unknown field '{unknown[0]}'. "
            f"The accepted fields are: {', '.join(FIELDS)}."
        )
    for field_name in FIELDS:
        if field_name not in data:
            raise WorkflowError(
                f"The workflow file {path} has no field '{field_name}'. "
                f"Each workflow file needs the field '{field_name}'."
            )

    return Workflow(
        name=_check_name(path, data["name"]),
        prompt=_check_prompt(path, data["prompt"]),
        tool_names=_check_tool_names(path, data["tools"]),
        source=path,
    )


def load_workflows(folder: str | Path | None = None, tools: ToolSet | None = None) -> WorkflowSet:
    """Read every workflow file in the folder and return the workflows.

    folder defaults to the workflow folder of the sector in the setting SECTOR in .env.
    A relative path starts at the project folder.
    tools defaults to the ToolSet from load_tools().
    Raises WorkflowError with the folder path or the file path when loading fails.
    """
    if folder is None:
        folder = sector_module.current_sector().workflow_folder
    folder = Path(folder)
    if not folder.is_absolute():
        folder = PROJECT_FOLDER / folder

    if not folder.exists():
        raise WorkflowError(
            f"The workflow folder {folder} does not exist. Check the value of {SETTING_NAME} in .env."
        )
    if not folder.is_dir():
        raise WorkflowError(
            f"The workflow folder {folder} is a file. Check the value of {SETTING_NAME} in .env."
        )

    paths = sorted(path for path in folder.iterdir() if path.suffix == FILE_EXTENSION and path.is_file())
    if not paths:
        raise WorkflowError(
            f"The workflow folder {folder} has no workflow file. A workflow file has the extension {FILE_EXTENSION}."
        )

    workflows = [read_workflow_file(path) for path in paths]
    if tools is None:
        tools = load_tools()
    return WorkflowSet(workflows, tools)


def load_workflows_at_start(folder: str | Path | None = None, tools: ToolSet | None = None) -> WorkflowSet:
    """Return the workflows from load_workflows(). A WorkflowError stops the program with a message."""
    try:
        return load_workflows(folder, tools)
    except WorkflowError as error:
        raise SystemExit(f"Workflow error: {error}") from None


def _check_name(path: Path, value: Any) -> str:
    """Return the workflow name. Raise WorkflowError when the name breaks the name rule."""
    if not isinstance(value, str) or not value:
        raise WorkflowError(f"The field 'name' in the workflow file {path} must be a text value that is not empty.")
    if not NAME_PATTERN.fullmatch(value):
        raise WorkflowError(
            f"The workflow name '{value}' in the workflow file {path} is not accepted. "
            "A workflow name has 1 to 64 characters. The allowed characters are letters, digits, '_' and '-'."
        )
    return value


def _check_prompt(path: Path, value: Any) -> str:
    """Return the prompt without spaces and line breaks at the start and the end."""
    if not isinstance(value, str) or not value.strip():
        raise WorkflowError(f"The field 'prompt' in the workflow file {path} must be a text value that is not empty.")
    prompt = value.strip()
    if len(prompt) > MAX_PROMPT_CHARACTERS:
        raise WorkflowError(
            f"The field 'prompt' in the workflow file {path} has {len(prompt)} characters. "
            f"The limit is {MAX_PROMPT_CHARACTERS} characters, because the backend model must get a short prompt."
        )
    return prompt


def _check_tool_names(path: Path, value: Any) -> tuple[str, ...]:
    """Return the tool names. Raise WorkflowError for a value that is not a list of unique text values."""
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise WorkflowError(
            f"The field 'tools' in the workflow file {path} must be a list of tool names, "
            'for example tools = ["check_hours"].'
        )
    seen: set[str] = set()
    for name in value:
        if name in seen:
            raise WorkflowError(
                f"The field 'tools' in the workflow file {path} names the tool '{name}' twice. Name each tool once."
            )
        seen.add(name)
    return tuple(value)
