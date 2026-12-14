"""Tests for receptionist/tools/loader.py.

Each test writes a sample adapter module into a temporary folder.
The test adds that folder to sys.path, so the loader can import the sample module by name.
No test sends a request over the network.
"""

import asyncio
import sys
import textwrap
import threading

import pytest

from receptionist import settings as settings_module
from receptionist.tools import (
    READ,
    WRITE,
    Tool,
    ToolDefinitionError,
    ToolLoadError,
    ToolSet,
    UnknownToolError,
    load_tools,
)

NUMBER_SCHEMA = {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]}

# A sample adapter with two tools. The read tool is a plain function.
# The write tool is an async function.
TWO_TOOL_ADAPTER = '''
from receptionist.tools import READ, WRITE, Tool

BOOKINGS = []


def check_hours(day):
    return {"day": day, "open": "09:00", "close": "17:00"}


async def book_appointment(patient_name, time):
    BOOKINGS.append((patient_name, time))
    return {"booked": True, "patient_name": patient_name, "time": time}


def get_tools():
    return [
        Tool(
            name="check_hours",
            description="Return the opening hours for one day.",
            parameters={
                "type": "object",
                "properties": {"day": {"type": "string"}},
                "required": ["day"],
            },
            access=READ,
            function=check_hours,
        ),
        Tool(
            name="book_appointment",
            description="Book an appointment for a patient.",
            parameters={
                "type": "object",
                "properties": {"patient_name": {"type": "string"}, "time": {"type": "string"}},
                "required": ["patient_name", "time"],
            },
            access=WRITE,
            function=book_appointment,
        ),
    ]
'''


@pytest.fixture
def adapter_folder(tmp_path, monkeypatch):
    """Add tmp_path to sys.path and return a function that writes an adapter module into tmp_path."""
    monkeypatch.syspath_prepend(str(tmp_path))
    written = []

    def write(module_name, source):
        (tmp_path / f"{module_name}.py").write_text(textwrap.dedent(source))
        written.append(module_name)
        return module_name

    yield write
    for module_name in written:
        sys.modules.pop(module_name, None)


def make_tool(name="lookup", access=READ, function=None, parameters=None):
    return Tool(
        name=name,
        description="A test tool.",
        parameters=parameters if parameters is not None else NUMBER_SCHEMA,
        access=access,
        function=function or (lambda x: x),
    )


# The "complete when" condition of the Tool loader component.


async def test_loads_sample_adapter_with_two_tools_and_calls_each_tool_by_name(adapter_folder):
    module_name = adapter_folder("sample_two_tool_adapter", TWO_TOOL_ADAPTER)

    tools = load_tools(module_name)

    assert tools.names() == ["check_hours", "book_appointment"]
    assert tools.get("check_hours").access == READ
    assert tools.get("book_appointment").access == WRITE

    hours = await tools.call("check_hours", {"day": "Tuesday"})
    assert hours == {"day": "Tuesday", "open": "09:00", "close": "17:00"}

    booking = await tools.call("book_appointment", {"patient_name": "Ana", "time": "Tuesday 10:30"})
    assert booking == {"booked": True, "patient_name": "Ana", "time": "Tuesday 10:30"}
    assert sys.modules[module_name].BOOKINGS == [("Ana", "Tuesday 10:30")]


# The tool record.


def test_tool_record_has_the_five_fields_and_the_write_label():
    tool = make_tool(access=WRITE)
    assert tool.name == "lookup"
    assert tool.description == "A test tool."
    assert tool.parameters == NUMBER_SCHEMA
    assert tool.access == "write"
    assert tool.is_write is True
    assert make_tool(access=READ).is_write is False


@pytest.mark.parametrize(
    "fields, words_in_message",
    [
        ({"name": ""}, ["name"]),
        ({"name": "has space"}, ["has space", "letters"]),
        ({"name": "x" * 65}, ["64"]),
        ({"access": "delete"}, ["lookup", "delete", "read", "write"]),
        ({"parameters": {"type": "string"}}, ["lookup", "object"]),
        ({"parameters": ["x"]}, ["lookup", "JSON Schema"]),
        ({"parameters": {"type": "object", "properties": []}}, ["lookup", "properties"]),
        ({"description": ""}, ["lookup", "description"]),
        ({"function": "not a function"}, ["lookup", "function"]),
    ],
)
def test_malformed_tool_record_is_rejected_with_a_message(fields, words_in_message):
    values = {
        "name": "lookup",
        "description": "A test tool.",
        "parameters": NUMBER_SCHEMA,
        "access": READ,
        "function": lambda x: x,
    }
    values.update(fields)
    with pytest.raises(ToolDefinitionError) as error:
        Tool(**values)
    for word in words_in_message:
        assert word in str(error.value)


def test_tool_record_keeps_a_copy_of_the_parameter_schema():
    schema = {"type": "object", "properties": {"x": {"type": "integer"}}}
    tool = make_tool(parameters=schema)
    schema["properties"]["y"] = {"type": "string"}
    assert "y" not in tool.parameters["properties"]


# Errors from load_tools.


def test_missing_adapter_module_names_the_module_and_the_setting(adapter_folder):
    with pytest.raises(ToolLoadError) as error:
        load_tools("no_such_adapter_module")
    assert "no_such_adapter_module" in str(error.value)
    assert "TOOL_ADAPTER" in str(error.value)


def test_missing_package_of_adapter_module_names_the_module(adapter_folder):
    with pytest.raises(ToolLoadError) as error:
        load_tools("no_such_package.adapter")
    assert "no_such_package.adapter" in str(error.value)
    assert "TOOL_ADAPTER" in str(error.value)


def test_import_error_inside_adapter_names_the_module_and_the_cause(adapter_folder):
    module_name = adapter_folder("adapter_with_bad_import", "import package_that_is_not_installed\n")
    with pytest.raises(ToolLoadError) as error:
        load_tools(module_name)
    assert module_name in str(error.value)
    assert "package_that_is_not_installed" in str(error.value)


def test_adapter_without_get_tools_names_the_module_and_the_setting(adapter_folder):
    module_name = adapter_folder("adapter_without_contract", "TOOLS = []\n")
    with pytest.raises(ToolLoadError) as error:
        load_tools(module_name)
    assert module_name in str(error.value)
    assert "get_tools" in str(error.value)
    assert "TOOL_ADAPTER" in str(error.value)


def test_duplicate_tool_name_stops_loading_and_names_the_tool(adapter_folder):
    source = """
    from receptionist.tools import READ, Tool

    def get_tools():
        schema = {"type": "object", "properties": {}}
        return [
            Tool("find_slot", "First.", schema, READ, lambda: 1),
            Tool("find_slot", "Second.", schema, READ, lambda: 2),
        ]
    """
    module_name = adapter_folder("adapter_with_duplicate", source)
    with pytest.raises(ToolLoadError) as error:
        load_tools(module_name)
    assert "find_slot" in str(error.value)
    assert module_name in str(error.value)


def test_item_that_is_not_a_tool_record_stops_loading(adapter_folder):
    source = """
    def get_tools():
        return [{"name": "find_slot"}]
    """
    module_name = adapter_folder("adapter_with_dict", source)
    with pytest.raises(ToolLoadError) as error:
        load_tools(module_name)
    assert "find_slot" in str(error.value)
    assert "Tool" in str(error.value)


def test_malformed_record_inside_get_tools_names_the_tool_and_the_module(adapter_folder):
    source = """
    from receptionist.tools import Tool

    def get_tools():
        return [Tool("find_slot", "Find a slot.", {"type": "object"}, "maybe", lambda: 1)]
    """
    module_name = adapter_folder("adapter_with_bad_label", source)
    with pytest.raises(ToolLoadError) as error:
        load_tools(module_name)
    assert "find_slot" in str(error.value)
    assert module_name in str(error.value)


def test_adapter_with_no_tools_stops_loading(adapter_folder):
    module_name = adapter_folder("adapter_with_no_tools", "def get_tools():\n    return []\n")
    with pytest.raises(ToolLoadError) as error:
        load_tools(module_name)
    assert module_name in str(error.value)


def test_load_tools_reads_the_module_name_from_the_settings(adapter_folder, monkeypatch, tmp_path):
    module_name = adapter_folder("adapter_from_settings", TWO_TOOL_ADAPTER)
    env = {"OPENAI_API_KEY": "sk-test", "OPENAI_BACKEND_MODEL": "test-model", "TOOL_ADAPTER": module_name}
    # The .env file does not exist, so load_settings reads only the env dictionary.
    test_settings = settings_module.load_settings(tmp_path / "missing.env", environ=env)
    monkeypatch.setattr("receptionist.tools.loader.get_settings", lambda: test_settings)

    tools = load_tools()

    assert tools.names() == ["check_hours", "book_appointment"]


# Calling tools.


async def test_unknown_tool_name_raises_an_error_that_names_the_tool():
    tools = ToolSet([make_tool("lookup")])
    with pytest.raises(UnknownToolError) as error:
        await tools.call("cancel_everything", {})
    assert "cancel_everything" in str(error.value)
    assert "lookup" in str(error.value)


async def test_arguments_that_are_not_a_mapping_are_rejected():
    tools = ToolSet([make_tool("lookup")])
    with pytest.raises(TypeError) as error:
        await tools.call("lookup", ["x"])
    assert "lookup" in str(error.value)


async def test_no_arguments_calls_the_function_with_no_arguments():
    tools = ToolSet([make_tool("ping", function=lambda: "pong", parameters={"type": "object", "properties": {}})])
    assert await tools.call("ping") == "pong"
    assert await tools.call("ping", None) == "pong"


async def test_plain_function_runs_in_a_worker_thread():
    main_thread = threading.get_ident()
    tools = ToolSet([make_tool("which_thread", function=lambda x: threading.get_ident())])
    assert await tools.call("which_thread", {"x": 1}) != main_thread


async def test_plain_functions_run_at_the_same_time():
    """Two plain functions that each wait for the other finish only when both run at the same time."""
    barrier = threading.Barrier(2, timeout=5)

    def wait_for_the_other(x):
        barrier.wait()
        return x

    tools = ToolSet([make_tool("first", function=wait_for_the_other), make_tool("second", function=wait_for_the_other)])
    results = await asyncio.wait_for(
        asyncio.gather(tools.call("first", {"x": 1}), tools.call("second", {"x": 2})), timeout=10
    )
    assert results == [1, 2]


async def test_async_function_runs_on_the_event_loop():
    main_thread = threading.get_ident()

    async def which_thread(x):
        return threading.get_ident()

    tools = ToolSet([make_tool("which_thread", function=which_thread)])
    assert await tools.call("which_thread", {"x": 1}) == main_thread


async def test_exception_from_a_tool_function_is_raised_to_the_caller():
    def broken(x):
        raise RuntimeError("database is closed")

    tools = ToolSet([make_tool("broken", function=broken)])
    with pytest.raises(RuntimeError, match="database is closed"):
        await tools.call("broken", {"x": 1})


# The tool set.


def test_tool_set_lists_read_and_write_tools_and_selects_a_subset():
    tools = ToolSet([make_tool("a", READ), make_tool("b", WRITE), make_tool("c", READ)])
    assert len(tools) == 3
    assert "b" in tools
    assert "z" not in tools
    assert [tool.name for tool in tools] == ["a", "b", "c"]
    assert tools.write_names() == ["b"]

    subset = tools.subset(["c", "a"])
    assert subset.names() == ["c", "a"]


def test_subset_with_an_unknown_name_names_the_tool():
    tools = ToolSet([make_tool("a")])
    with pytest.raises(UnknownToolError) as error:
        tools.subset(["a", "missing_tool"])
    assert "missing_tool" in str(error.value)


def test_tool_set_rejects_a_duplicate_name():
    with pytest.raises(ToolDefinitionError) as error:
        ToolSet([make_tool("a"), make_tool("a")])
    assert "'a'" in str(error.value)
