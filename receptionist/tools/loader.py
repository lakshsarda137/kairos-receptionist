"""The tool record and the function that loads the tool adapter module.

Every other module gets tools from load_tools(). No other module imports a tool adapter module.

Adapter contract
----------------
The setting SECTOR in .env names the sector folder. The tool adapter module of the sector
is sectors/<sector>/adapter.py, for example "sectors.dental.adapter" (see receptionist/sector.py).
load_tools() also accepts any other import name, for example the name of a test module.
The tool adapter module must define a function with this signature:

    def get_tools() -> list[Tool]

get_tools() takes no arguments. get_tools() returns at least one Tool record.
Each Tool record has a unique name.

Each Tool record has seven fields:

- name: 1 to 64 characters. The allowed characters are letters, digits, "_" and "-".
- description: a sentence for the backend model about when to use the tool.
- parameters: a JSON Schema object with "type": "object". The backend model client
  sends the schema to OpenAI as the function "parameters" and to Amazon Bedrock as the "inputSchema".
- access: READ ("read") or WRITE ("write"). A write tool changes stored data.
- function: a plain function or an async function. The loader passes the tool
  arguments to the function as keyword arguments. The function returns a value that
  the json module can encode.
- verifies_identity: True for a tool whose successful result proves the identity of a patient, such as
  find_patient. The default is False. The result of such a tool must have "ok": True.
  The delegation runner refuses each "patient_id" argument and each "appointment_id" argument that was
  not verified in the current call (receptionist/verified_ids.py). An adapter tool must use these two
  argument names, because the runner checks only these names.
- needs_next_step: True for a tool whose result only prepares another tool, such as find_patient before a booking.
  The default is False. When every result of one backend response comes from such tools, the backend model
  continues. Otherwise the server sends the results directly to GPT-Live (receptionist/direct_results.py).

The name rule comes from the Amazon Bedrock ToolSpecification reference:
"Length Constraints: Minimum length of 1. Maximum length of 64. Pattern: [a-zA-Z0-9_-]+"
(https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_ToolSpecification.html).
The OpenAI reference describes "parameters" as "A JSON schema object describing the parameters
of the function." (https://developers.openai.com/api/reference/resources/responses/methods/create).

The loader does not check the arguments against the JSON Schema.
The loader does not block a write tool. The delegation runner checks the caller's
confirmation before the delegation runner calls a write tool.
"""

from __future__ import annotations

import asyncio
import copy
import importlib
import inspect
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator, Mapping

from receptionist import sector as sector_module

READ = "read"
WRITE = "write"
ACCESS_LABELS = (READ, WRITE)

ADAPTER_FUNCTION = "get_tools"
SETTING_NAME = "SECTOR"
NAME_PATTERN = re.compile(r"[a-zA-Z0-9_-]{1,64}")


class ToolDefinitionError(ValueError):
    """A tool record has a missing or wrong field, or two tool records have the same name."""


class ToolLoadError(Exception):
    """The tool adapter module of the sector in SECTOR cannot be imported or does not follow the adapter contract."""


class UnknownToolError(LookupError):
    """A tool name does not match any loaded tool."""

    def __str__(self) -> str:
        # LookupError puts quotes around the message. The message is returned without quotes.
        return str(self.args[0]) if self.args else ""


@dataclass(frozen=True)
class Tool:
    """One tool: a name, a description, a JSON Schema parameter object, a read or write label, a function and two marks."""

    name: str
    description: str
    parameters: Mapping[str, Any]
    access: str
    function: Callable[..., Any]
    verifies_identity: bool = False
    needs_next_step: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ToolDefinitionError("A tool record has an empty name. Each tool needs a name.")
        if not NAME_PATTERN.fullmatch(self.name):
            raise ToolDefinitionError(
                f"The tool name '{self.name}' is not accepted. A tool name has 1 to 64 characters. "
                "The allowed characters are letters, digits, '_' and '-'."
            )
        if not isinstance(self.description, str) or not self.description.strip():
            raise ToolDefinitionError(f"The tool '{self.name}' has an empty description.")
        if self.access not in ACCESS_LABELS:
            raise ToolDefinitionError(
                f"The tool '{self.name}' has the access label '{self.access}'. The accepted labels are 'read' and 'write'."
            )
        if not isinstance(self.parameters, Mapping):
            raise ToolDefinitionError(
                f"The parameters of the tool '{self.name}' must be a JSON Schema object (a dict)."
            )
        if self.parameters.get("type") != "object":
            raise ToolDefinitionError(
                f"The parameters of the tool '{self.name}' must have \"type\": \"object\"."
            )
        if "properties" in self.parameters and not isinstance(self.parameters["properties"], Mapping):
            raise ToolDefinitionError(
                f"The \"properties\" entry in the parameters of the tool '{self.name}' must be a dict."
            )
        if not callable(self.function):
            raise ToolDefinitionError(f"The function of the tool '{self.name}' cannot be called.")
        # The record stores its own copy, so a later change to the adapter's dict does not change the record.
        object.__setattr__(self, "parameters", copy.deepcopy(dict(self.parameters)))

    @property
    def is_write(self) -> bool:
        """True when the tool changes stored data."""
        return self.access == WRITE


async def call_tool(tool: Tool, arguments: Mapping[str, Any] | None = None) -> Any:
    """Call the function of one tool with the arguments as keyword arguments and return the result.

    An async function runs on the event loop. A plain function runs in a worker thread,
    so a slow plain function does not stop other tasks on the event loop.
    An exception from the tool function is raised to the caller unchanged.
    """
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, Mapping):
        raise TypeError(
            f"The arguments for the tool '{tool.name}' must be a dict. The arguments are a {type(arguments).__name__}."
        )
    keyword_arguments = dict(arguments)
    if inspect.iscoroutinefunction(tool.function):
        return await tool.function(**keyword_arguments)
    result = await asyncio.to_thread(tool.function, **keyword_arguments)
    # A callable object can return a coroutine without being an async function.
    if inspect.isawaitable(result):
        result = await result
    return result


class ToolSet:
    """An ordered group of tool records with unique names."""

    def __init__(self, tools: Iterable[Tool]) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            if not isinstance(tool, Tool):
                raise ToolDefinitionError(f"A ToolSet accepts only Tool records. One item is a {type(tool).__name__}.")
            if tool.name in self._tools:
                raise ToolDefinitionError(f"Two tools have the name '{tool.name}'. Each tool name must be unique.")
            self._tools[tool.name] = tool

    def __iter__(self) -> Iterator[Tool]:
        return iter(self._tools.values())

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __repr__(self) -> str:
        return f"ToolSet({self.names()!r})"

    def names(self) -> list[str]:
        """Return the tool names in the order that the adapter gave the tools."""
        return list(self._tools)

    def write_names(self) -> list[str]:
        """Return the names of the write tools."""
        return [tool.name for tool in self._tools.values() if tool.is_write]

    def get(self, name: str) -> Tool:
        """Return the tool record with this name. Raise UnknownToolError for an unknown name."""
        try:
            return self._tools[name]
        except KeyError:
            raise UnknownToolError(
                f"No tool has the name '{name}'. The loaded tools are: {', '.join(self._tools) or '(none)'}."
            ) from None

    def subset(self, names: Iterable[str]) -> ToolSet:
        """Return a new ToolSet with only the named tools, in the given order.

        A workflow uses subset() to give the backend model only the tools of the current workflow.
        """
        return ToolSet([self.get(name) for name in names])

    async def call(self, name: str, arguments: Mapping[str, Any] | None = None) -> Any:
        """Call the tool with this name and return the result of the tool function."""
        return await call_tool(self.get(name), arguments)


def load_tools(module_name: str | None = None) -> ToolSet:
    """Import the tool adapter module and return the tools from the get_tools() function of the module.

    module_name defaults to the tool adapter module of the sector in the setting SECTOR in .env.
    Raises ToolLoadError with the module name and the setting name when loading fails.
    """
    if module_name is None:
        module_name = sector_module.current_sector().tool_adapter
    where = f"the tool adapter module '{module_name}' (setting {SETTING_NAME} in .env)"

    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as error:
        missing = error.name or ""
        if missing == module_name or module_name.startswith(missing + "."):
            raise ToolLoadError(
                f"Python cannot find {where}. Check the value of {SETTING_NAME} in .env."
            ) from error
        raise ToolLoadError(f"Python cannot import {where}: {error}") from error
    except Exception as error:
        raise ToolLoadError(f"Importing {where} raised an error: {error}") from error

    get_tools = getattr(module, ADAPTER_FUNCTION, None)
    if not callable(get_tools):
        raise ToolLoadError(
            f"{where[0].upper()}{where[1:]} has no function {ADAPTER_FUNCTION}(). "
            f"A tool adapter module must define {ADAPTER_FUNCTION}() and return a list of Tool records."
        )

    try:
        items = list(get_tools())
    except Exception as error:
        raise ToolLoadError(f"{ADAPTER_FUNCTION}() in {where} raised an error: {error}") from error

    if not items:
        raise ToolLoadError(f"{ADAPTER_FUNCTION}() in {where} returned no tools.")

    for position, item in enumerate(items, start=1):
        if not isinstance(item, Tool):
            raise ToolLoadError(
                f"Item {position} from {ADAPTER_FUNCTION}() in {where} is a {type(item).__name__}"
                f"{_describe_name(item)}. Each item must be a Tool record from receptionist.tools."
            )

    try:
        return ToolSet(items)
    except ToolDefinitionError as error:
        raise ToolLoadError(f"{ADAPTER_FUNCTION}() in {where} returned a wrong tool list: {error}") from error


def _describe_name(item: Any) -> str:
    """Return ' named X' when the item carries a name, so the error message names the tool."""
    name = item.get("name") if isinstance(item, Mapping) else getattr(item, "name", None)
    return f" named '{name}'" if isinstance(name, str) and name else ""
