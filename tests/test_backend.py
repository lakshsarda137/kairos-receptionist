"""Tests for the backend model client in receptionist/backend.

No test sends a network request. Each test gives the backend model client a fake client object.
The fake OpenAI client has a responses.create method. The fake Bedrock client has a converse method.
Each fake client returns a response with the shape that the provider documentation gives.
"""

import asyncio
import dataclasses
import threading
import json
import time
from datetime import datetime
from types import SimpleNamespace

import pytest

from receptionist.backend import (
    BackendResponseError,
    BackendResult,
    Message,
    ToolCall,
    ToolResult,
    create_backend_client,
    first_answer,
)
from receptionist import backend as backend_module
from receptionist import clock
from receptionist.backend.bedrock_client import BedrockBackendClient
from receptionist.backend.openai_client import OpenAIBackendClient
from receptionist.settings import Settings
from receptionist.tools.loader import READ, WRITE, Tool, ToolSet

PROMPT = "You book dental appointments. Call the tools to answer."

# 2026-12-14 is a Monday. The fixture sets the clock to this time, so the date sentence is the same in every test.
NOW = datetime(2026, 12, 14, 9, 30)
# The backend model client puts the date sentence before the prompt in every request.
DATED_PROMPT = clock.date_line(NOW) + "\n\n" + PROMPT


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: NOW)

CONVERSATION = [
    Message(role="user", text="Hi, what time do you open on Monday?"),
    Message(role="assistant", text="Let me check that for you."),
    Message(role="user", text="Also, is there a free slot on Monday morning?"),
]

HOURS_SCHEMA = {
    "type": "object",
    "properties": {"day": {"type": "string"}},
    "required": ["day"],
}
SLOTS_SCHEMA = {
    "type": "object",
    "properties": {"date": {"type": "string"}, "part_of_day": {"type": "string"}},
    "required": ["date"],
}


def make_tools() -> ToolSet:
    return ToolSet(
        [
            Tool(
                name="get_hours",
                description="Use when the caller asks when the office is open.",
                parameters=HOURS_SCHEMA,
                access=READ,
                function=lambda day: {"day": day, "open": "08:00"},
            ),
            Tool(
                name="find_slots",
                description="Use when the caller asks for a free appointment time.",
                parameters=SLOTS_SCHEMA,
                access=READ,
                function=lambda date, part_of_day="any": [],
            ),
            Tool(
                name="book_slot",
                description="Use when the caller has confirmed a booking.",
                parameters={"type": "object", "properties": {"slot_id": {"type": "string"}}},
                access=WRITE,
                function=lambda slot_id: {"booked": slot_id},
            ),
        ]
    )


def make_settings(provider: str = "openai") -> Settings:
    return Settings(
        openai_api_key="test-key-not-real",
        live_model="gpt-live-1.1",
        backend_provider=provider,
        aws_profile="default",
        aws_region="us-west-2",
        bedrock_backend_model="openai.gpt-oss-120b-1:0",
        openai_backend_model="gpt-5-mini",
        sector="dental",
    )


# conftest.py replaces warm_up() in each test. The name keeps the real method.
REAL_WARM_UP = getattr(OpenAIBackendClient, "warm_up", None)


# ---------------------------------------------------------------------------
# Fake OpenAI client. The response shape follows the function calling guide:
# https://developers.openai.com/api/docs/guides/function-calling
# ---------------------------------------------------------------------------


def openai_function_call(call_id: str, name: str, arguments: dict, item_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        type="function_call",
        id=item_id,
        call_id=call_id,
        name=name,
        arguments=json.dumps(arguments),
        status="completed",
    )


def openai_message(text: str) -> SimpleNamespace:
    return SimpleNamespace(
        type="message",
        id="msg_1",
        role="assistant",
        status="completed",
        content=[SimpleNamespace(type="output_text", text=text, annotations=[])],
    )


class FakeRawResponse:
    """The raw response of responses.with_raw_response.create(): the HTTP headers and parse()."""

    def __init__(self, response, headers: dict) -> None:
        self._response = response
        self.headers = headers

    def parse(self):
        return self._response


class FakeOpenAIResponses:
    def __init__(self, outputs: list[list], delay_seconds: float = 0.0, delays: list[float] | None = None, headers: dict | None = None) -> None:
        self.outputs = list(outputs)
        self.delay_seconds = delay_seconds
        # The delay of each request in order. After the list, each request waits delay_seconds.
        self.delays = list(delays or [])
        self.headers = dict(headers or {})
        self.requests: list[dict] = []
        self.with_raw_response = SimpleNamespace(create=self._raw_create)

    async def create(self, **request):
        self.requests.append(request)
        delay = self.delays.pop(0) if self.delays else self.delay_seconds
        if delay:
            await asyncio.sleep(delay)
        return SimpleNamespace(id=f"resp_{len(self.requests)}", output=self.outputs.pop(0))

    async def _raw_create(self, **request):
        return FakeRawResponse(await self.create(**request), dict(self.headers))


class FakeOpenAIClient:
    def __init__(self, outputs: list[list], delay_seconds: float = 0.0, delays: list[float] | None = None, headers: dict | None = None) -> None:
        self.responses = FakeOpenAIResponses(outputs, delay_seconds, delays, headers)


TWO_OPENAI_CALLS = [
    SimpleNamespace(type="reasoning", id="rs_1", summary=[]),
    openai_function_call("call_hours", "get_hours", {"day": "Monday"}, "fc_1"),
    openai_function_call("call_slots", "find_slots", {"date": "2026-12-21", "part_of_day": "morning"}, "fc_2"),
]


# ---------------------------------------------------------------------------
# Fake Bedrock client. The response shape follows the Converse API reference:
# https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html
# ---------------------------------------------------------------------------


def bedrock_response(content: list[dict], stop_reason: str, latency_ms: int = 412) -> dict:
    return {
        "output": {"message": {"role": "assistant", "content": content}},
        "stopReason": stop_reason,
        "usage": {"inputTokens": 120, "outputTokens": 40, "totalTokens": 160},
        "metrics": {"latencyMs": latency_ms},
    }


class FakeBedrockClient:
    def __init__(self, responses: list[dict], delay_seconds: float = 0.0, delays: list[float] | None = None) -> None:
        self.responses = list(responses)
        self.delay_seconds = delay_seconds
        # The delay of each request in order. After the list, each request waits delay_seconds.
        self.delays = list(delays or [])
        self.requests: list[dict] = []
        self._lock = threading.Lock()

    def converse(self, **request):
        with self._lock:
            self.requests.append(request)
            delay = self.delays.pop(0) if self.delays else self.delay_seconds
        if delay:
            time.sleep(delay)
        with self._lock:
            return self.responses.pop(0)


TWO_BEDROCK_CALLS = bedrock_response(
    [
        {"text": "I will check the hours and the free times."},
        {"toolUse": {"toolUseId": "tooluse_hours", "name": "get_hours", "input": {"day": "Monday"}}},
        {
            "toolUse": {
                "toolUseId": "tooluse_slots",
                "name": "find_slots",
                "input": {"date": "2026-12-21", "part_of_day": "morning"},
            }
        },
    ],
    "tool_use",
)


# ---------------------------------------------------------------------------
# The "complete when" condition: the same test conversation returns a tool call from each provider.
# ---------------------------------------------------------------------------


def fake_client_for(provider: str):
    if provider == "openai":
        return FakeOpenAIClient([TWO_OPENAI_CALLS])
    return FakeBedrockClient([TWO_BEDROCK_CALLS])


@pytest.mark.parametrize("provider", ["openai", "bedrock"])
async def test_same_conversation_returns_tool_calls_from_each_provider(provider):
    backend = create_backend_client(make_settings(provider), client=fake_client_for(provider))

    result = await backend.respond(PROMPT, CONVERSATION, make_tools())

    assert isinstance(result, BackendResult)
    assert result.provider == provider
    assert result.has_tool_calls
    assert [call.name for call in result.tool_calls] == ["get_hours", "find_slots"]
    assert result.tool_calls[0].arguments == {"day": "Monday"}
    assert result.tool_calls[1].arguments == {"date": "2026-12-21", "part_of_day": "morning"}
    assert all(isinstance(call, ToolCall) for call in result.tool_calls)
    assert all(isinstance(call.arguments, dict) for call in result.tool_calls)


# ---------------------------------------------------------------------------
# Provider selection
# ---------------------------------------------------------------------------


def test_create_backend_client_selects_the_module_from_backend_provider():
    openai_backend = create_backend_client(make_settings("openai"), client=FakeOpenAIClient([]))
    bedrock_backend = create_backend_client(make_settings("bedrock"), client=FakeBedrockClient([]))

    assert isinstance(openai_backend, OpenAIBackendClient)
    assert isinstance(bedrock_backend, BedrockBackendClient)


def test_create_backend_client_rejects_an_unknown_provider():
    with pytest.raises(ValueError, match="BACKEND_PROVIDER"):
        create_backend_client(make_settings("mistral"), client=object())


# ---------------------------------------------------------------------------
# OpenAI module
# ---------------------------------------------------------------------------


async def test_openai_request_uses_the_responses_api_function_format():
    fake = FakeOpenAIClient([TWO_OPENAI_CALLS])
    backend = OpenAIBackendClient(make_settings("openai"), client=fake)

    await backend.respond(PROMPT, CONVERSATION, make_tools())

    request = fake.responses.requests[0]
    assert request["model"] == "gpt-5-mini"
    assert request["instructions"] == DATED_PROMPT
    assert request["parallel_tool_calls"] is True
    assert request["input"] == [
        {"role": "user", "content": "Hi, what time do you open on Monday?"},
        {"role": "assistant", "content": "Let me check that for you."},
        {"role": "user", "content": "Also, is there a free slot on Monday morning?"},
    ]
    assert request["tools"][0] == {
        "type": "function",
        "name": "get_hours",
        "description": "Use when the caller asks when the office is open.",
        "parameters": HOURS_SCHEMA,
        "strict": False,
    }
    assert [tool["name"] for tool in request["tools"]] == ["get_hours", "find_slots", "book_slot"]


async def test_openai_request_sends_reasoning_effort_none_by_default():
    fake = FakeOpenAIClient([TWO_OPENAI_CALLS])
    backend = OpenAIBackendClient(make_settings("openai"), client=fake)

    await backend.respond(PROMPT, CONVERSATION, make_tools())

    assert fake.responses.requests[0]["reasoning"] == {"effort": "none"}


async def test_openai_request_and_follow_up_send_the_reasoning_effort_setting():
    fake = FakeOpenAIClient([TWO_OPENAI_CALLS, [openai_message("Done.")]])
    settings = dataclasses.replace(make_settings("openai"), openai_reasoning_effort="low")
    backend = OpenAIBackendClient(settings, client=fake)

    first = await backend.respond(PROMPT, CONVERSATION, make_tools())
    results = [ToolResult(call_id=tool_call.call_id, output={"ok": True}) for tool_call in first.tool_calls]
    await backend.send_tool_results(first, results)

    assert [request["reasoning"] for request in fake.responses.requests] == [{"effort": "low"}, {"effort": "low"}]


@pytest.mark.parametrize("effort, include", [("none", None), ("low", ["reasoning.encrypted_content"])])
async def test_no_openai_request_stores_the_response_at_openai(effort, include):
    """Storing the response added about 1 second to each request. Without storage, a follow-up needs the encrypted reasoning."""
    fake = FakeOpenAIClient([TWO_OPENAI_CALLS, [openai_message("Done.")]])
    settings = dataclasses.replace(make_settings("openai"), openai_reasoning_effort=effort)
    backend = OpenAIBackendClient(settings, client=fake)
    first = await backend.respond(PROMPT, CONVERSATION, make_tools())
    await backend.send_tool_results(first, [ToolResult(call_id=item.call_id, output={"ok": True}) for item in first.tool_calls])
    assert [request["store"] for request in fake.responses.requests] == [False, False]
    assert [request.get("include") for request in fake.responses.requests] == [include, include]


async def test_the_last_instruction_of_an_openai_request_comes_after_the_conversation_and_not_in_the_follow_up():
    fake = FakeOpenAIClient([TWO_OPENAI_CALLS, [openai_message("Done.")]])
    backend = OpenAIBackendClient(make_settings("openai"), client=fake)
    first = await backend.respond(PROMPT, CONVERSATION, make_tools(), last_instruction="Call every tool now.")
    await backend.send_tool_results(first, [ToolResult(call_id=item.call_id, output={"ok": True}) for item in first.tool_calls])
    request, follow_up = fake.responses.requests
    assert request["input"][-1] == {"role": "developer", "content": "Call every tool now."}
    assert all(not isinstance(item, dict) or item.get("role") != "developer" for item in follow_up["input"])


async def test_the_last_instruction_of_a_bedrock_request_is_the_end_of_the_system_prompt():
    """The Converse API accepts only the roles user and assistant in the messages."""
    fake = FakeBedrockClient([TWO_BEDROCK_CALLS])
    backend = BedrockBackendClient(make_settings("bedrock"), client=fake)
    result = await backend.respond(PROMPT, CONVERSATION, make_tools(), last_instruction="Call every tool now.")
    assert fake.requests[0]["system"][0]["text"].endswith("Call every tool now.")
    assert "Call every tool now." not in result.prompt


async def test_the_openai_client_keeps_an_idle_connection_open(monkeypatch):
    """The turns of a call are more than 5 seconds apart. The default setting closes an idle connection after 5 seconds."""
    import openai

    seen = []
    real = openai.DefaultAsyncHttpxClient
    monkeypatch.setattr(openai, "DefaultAsyncHttpxClient", lambda **options: seen.append(options) or real(**options))
    OpenAIBackendClient(make_settings("openai"))
    assert seen[0]["limits"].keepalive_expiry >= 600


async def test_warm_up_reads_the_model_record_and_ignores_an_error():
    asked = []

    async def retrieve(model):
        asked.append(model)
        raise ConnectionError("no network")

    client = SimpleNamespace(models=SimpleNamespace(retrieve=retrieve))
    await REAL_WARM_UP(OpenAIBackendClient(make_settings("openai"), client=client))
    assert asked == ["gpt-5-mini"]


async def test_openai_response_with_several_function_calls_returns_each_call():
    backend = OpenAIBackendClient(make_settings("openai"), client=FakeOpenAIClient([TWO_OPENAI_CALLS]))

    result = await backend.respond(PROMPT, CONVERSATION, make_tools())

    assert result.text == ""
    assert result.tool_calls == (
        ToolCall(call_id="call_hours", name="get_hours", arguments={"day": "Monday"}),
        ToolCall(
            call_id="call_slots",
            name="find_slots",
            arguments={"date": "2026-12-21", "part_of_day": "morning"},
        ),
    )
    assert result.model == "gpt-5-mini"
    assert result.duration_ms >= 0


async def test_openai_response_returns_the_token_counts_of_the_usage_field():
    fake = FakeOpenAIClient([[openai_message("We open at 8 in the morning.")]])
    usage = SimpleNamespace(
        input_tokens=900, output_tokens=75, output_tokens_details=SimpleNamespace(reasoning_tokens=60), total_tokens=975
    )

    async def create(**request):
        return SimpleNamespace(id="resp_1", output=fake.responses.outputs.pop(0), usage=usage)

    fake.responses.create = create
    backend = OpenAIBackendClient(make_settings("openai"), client=fake)

    result = await backend.respond(PROMPT, CONVERSATION, make_tools())

    assert (result.input_tokens, result.output_tokens, result.reasoning_tokens) == (900, 75, 60)


async def test_openai_response_without_usage_returns_no_token_counts():
    fake = FakeOpenAIClient([[openai_message("We open at 8 in the morning.")]])
    backend = OpenAIBackendClient(make_settings("openai"), client=fake)

    result = await backend.respond(PROMPT, CONVERSATION, make_tools())

    assert (result.input_tokens, result.output_tokens, result.reasoning_tokens) == (None, None, None)


async def test_openai_result_has_the_processing_time_header():
    fake = FakeOpenAIClient([[openai_message("Hello.")]], headers={"openai-processing-ms": "812"})
    backend = OpenAIBackendClient(make_settings("openai"), client=fake)

    result = await backend.respond(PROMPT, CONVERSATION, make_tools())

    assert result.provider_latency_ms == 812.0


async def test_openai_result_without_the_processing_time_header_has_no_provider_latency():
    fake = FakeOpenAIClient([[openai_message("Hello.")]])
    backend = OpenAIBackendClient(make_settings("openai"), client=fake)

    result = await backend.respond(PROMPT, CONVERSATION, make_tools())

    assert result.provider_latency_ms is None


async def test_openai_text_reply_returns_text_and_no_tool_calls():
    fake = FakeOpenAIClient([[openai_message("We open at 8 in the morning.")]])
    backend = OpenAIBackendClient(make_settings("openai"), client=fake)

    result = await backend.respond(PROMPT, CONVERSATION, make_tools())

    assert result.text == "We open at 8 in the morning."
    assert result.tool_calls == ()
    assert not result.has_tool_calls


async def test_openai_follow_up_sends_the_model_output_and_one_output_item_per_call():
    fake = FakeOpenAIClient([TWO_OPENAI_CALLS, [openai_message("We open at 8. A 9 o'clock slot is free.")]])
    backend = OpenAIBackendClient(make_settings("openai"), client=fake)
    first = await backend.respond(PROMPT, CONVERSATION, make_tools())

    second = await backend.send_tool_results(
        first,
        [
            ToolResult(call_id="call_hours", output={"day": "Monday", "open": "08:00"}),
            ToolResult(call_id="call_slots", output="09:00"),
        ],
    )

    follow_up = fake.responses.requests[1]
    assert follow_up["instructions"] == DATED_PROMPT
    assert follow_up["tools"] == fake.responses.requests[0]["tools"]
    sent = follow_up["input"]
    # The conversation, then every output item of the first response, then one output item per call.
    assert sent[:3] == fake.responses.requests[0]["input"]
    assert sent[3:6] == TWO_OPENAI_CALLS
    assert sent[6:] == [
        {"type": "function_call_output", "call_id": "call_hours", "output": '{"day": "Monday", "open": "08:00"}'},
        {"type": "function_call_output", "call_id": "call_slots", "output": "09:00"},
    ]
    assert second.text == "We open at 8. A 9 o'clock slot is free."


async def test_openai_function_call_with_arguments_that_are_not_json_raises_an_error():
    broken = SimpleNamespace(type="function_call", id="fc_9", call_id="call_9", name="get_hours", arguments="{day")
    backend = OpenAIBackendClient(make_settings("openai"), client=FakeOpenAIClient([[broken]]))

    with pytest.raises(BackendResponseError, match="get_hours"):
        await backend.respond(PROMPT, CONVERSATION, make_tools())


async def test_openai_request_without_tools_sends_no_tool_settings():
    fake = FakeOpenAIClient([[openai_message("Hello.")]])
    backend = OpenAIBackendClient(make_settings("openai"), client=fake)

    await backend.respond(PROMPT, CONVERSATION, ToolSet([]))

    assert "tools" not in fake.responses.requests[0]
    assert "parallel_tool_calls" not in fake.responses.requests[0]


# ---------------------------------------------------------------------------
# Bedrock module
# ---------------------------------------------------------------------------


async def test_bedrock_request_uses_the_converse_tool_format():
    fake = FakeBedrockClient([TWO_BEDROCK_CALLS])
    backend = BedrockBackendClient(make_settings("bedrock"), client=fake)

    await backend.respond(PROMPT, CONVERSATION, make_tools())

    request = fake.requests[0]
    assert request["modelId"] == "openai.gpt-oss-120b-1:0"
    assert request["system"] == [{"text": DATED_PROMPT}]
    assert request["messages"] == [
        {"role": "user", "content": [{"text": "Hi, what time do you open on Monday?"}]},
        {"role": "assistant", "content": [{"text": "Let me check that for you."}]},
        {"role": "user", "content": [{"text": "Also, is there a free slot on Monday morning?"}]},
    ]
    assert request["toolConfig"]["tools"][0] == {
        "toolSpec": {
            "name": "get_hours",
            "description": "Use when the caller asks when the office is open.",
            "inputSchema": {"json": HOURS_SCHEMA},
        }
    }
    assert len(request["toolConfig"]["tools"]) == 3


async def test_bedrock_response_with_several_tool_use_blocks_returns_each_call():
    backend = BedrockBackendClient(make_settings("bedrock"), client=FakeBedrockClient([TWO_BEDROCK_CALLS]))

    result = await backend.respond(PROMPT, CONVERSATION, make_tools())

    assert result.text == "I will check the hours and the free times."
    assert result.tool_calls == (
        ToolCall(call_id="tooluse_hours", name="get_hours", arguments={"day": "Monday"}),
        ToolCall(
            call_id="tooluse_slots",
            name="find_slots",
            arguments={"date": "2026-12-21", "part_of_day": "morning"},
        ),
    )
    assert result.stop_reason == "tool_use"
    assert result.provider_latency_ms == 412
    assert result.model == "openai.gpt-oss-120b-1:0"


async def test_bedrock_text_reply_returns_text_and_no_tool_calls():
    reply = bedrock_response([{"text": "We open at 8 in the morning."}], "end_turn")
    backend = BedrockBackendClient(make_settings("bedrock"), client=FakeBedrockClient([reply]))

    result = await backend.respond(PROMPT, CONVERSATION, make_tools())

    assert result.text == "We open at 8 in the morning."
    assert result.tool_calls == ()
    assert result.stop_reason == "end_turn"
    # bedrock_response() reports 120 input tokens and 40 output tokens. Bedrock reports no reasoning tokens.
    assert (result.input_tokens, result.output_tokens, result.reasoning_tokens) == (120, 40, None)


async def test_bedrock_follow_up_sends_all_tool_results_in_one_user_message():
    final = bedrock_response([{"text": "We open at 8. A 9 o'clock slot is free."}], "end_turn")
    fake = FakeBedrockClient([TWO_BEDROCK_CALLS, final])
    backend = BedrockBackendClient(make_settings("bedrock"), client=fake)
    first = await backend.respond(PROMPT, CONVERSATION, make_tools())

    second = await backend.send_tool_results(
        first,
        [
            ToolResult(call_id="tooluse_hours", output={"day": "Monday", "open": "08:00"}),
            ToolResult(call_id="tooluse_slots", output="The calendar is not available.", is_error=True),
        ],
    )

    follow_up = fake.requests[1]
    assert follow_up["toolConfig"] == fake.requests[0]["toolConfig"]
    assert follow_up["system"] == [{"text": DATED_PROMPT}]
    messages = follow_up["messages"]
    assert messages[:3] == fake.requests[0]["messages"]
    assert messages[3] == TWO_BEDROCK_CALLS["output"]["message"]
    assert messages[4] == {
        "role": "user",
        "content": [
            {
                "toolResult": {
                    "toolUseId": "tooluse_hours",
                    "content": [{"json": {"day": "Monday", "open": "08:00"}}],
                    "status": "success",
                }
            },
            {
                "toolResult": {
                    "toolUseId": "tooluse_slots",
                    "content": [{"text": "The calendar is not available."}],
                    "status": "error",
                }
            },
        ],
    }
    assert len(messages) == 5
    assert second.text == "We open at 8. A 9 o'clock slot is free."


async def test_bedrock_tool_result_that_is_not_a_dict_is_sent_as_json_text():
    final = bedrock_response([{"text": "No slots."}], "end_turn")
    fake = FakeBedrockClient([TWO_BEDROCK_CALLS, final])
    backend = BedrockBackendClient(make_settings("bedrock"), client=fake)
    first = await backend.respond(PROMPT, CONVERSATION, make_tools())

    await backend.send_tool_results(
        first,
        [ToolResult(call_id="tooluse_hours", output="08:00"), ToolResult(call_id="tooluse_slots", output=[])],
    )

    blocks = fake.requests[1]["messages"][4]["content"]
    assert blocks[0]["toolResult"]["content"] == [{"text": "08:00"}]
    assert blocks[1]["toolResult"]["content"] == [{"text": "[]"}]


async def test_bedrock_joins_consecutive_messages_with_the_same_role():
    fake = FakeBedrockClient([bedrock_response([{"text": "Yes."}], "end_turn")])
    backend = BedrockBackendClient(make_settings("bedrock"), client=fake)
    conversation = [Message("user", "Hello."), Message("user", "Are you open today?")]

    await backend.respond(PROMPT, conversation, make_tools())

    assert fake.requests[0]["messages"] == [
        {"role": "user", "content": [{"text": "Hello."}, {"text": "Are you open today?"}]}
    ]


async def test_bedrock_request_without_tools_sends_no_tool_config():
    fake = FakeBedrockClient([bedrock_response([{"text": "Hello."}], "end_turn")])
    backend = BedrockBackendClient(make_settings("bedrock"), client=fake)

    await backend.respond(PROMPT, CONVERSATION, ToolSet([]))

    assert "toolConfig" not in fake.requests[0]


# ---------------------------------------------------------------------------
# Checks that apply to the OpenAI module and the Bedrock module
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("provider", ["openai", "bedrock"])
async def test_duration_ms_records_the_time_of_the_request(provider):
    if provider == "openai":
        fake = FakeOpenAIClient([TWO_OPENAI_CALLS], delay_seconds=0.05)
    else:
        fake = FakeBedrockClient([TWO_BEDROCK_CALLS], delay_seconds=0.05)
    backend = create_backend_client(make_settings(provider), client=fake)

    result = await backend.respond(PROMPT, CONVERSATION, make_tools())

    assert 45 <= result.duration_ms < 2000


def sent_prompts(provider: str, fake) -> list[str]:
    """Return the prompt text of each request that the fake client received."""
    if provider == "openai":
        return [request["instructions"] for request in fake.responses.requests]
    return [request["system"][0]["text"] for request in fake.requests]


@pytest.mark.parametrize("provider", ["openai", "bedrock"])
async def test_every_request_states_today_s_date_and_weekday(provider):
    if provider == "openai":
        fake = FakeOpenAIClient([TWO_OPENAI_CALLS, [openai_message("We open at 8.")]])
    else:
        fake = FakeBedrockClient([TWO_BEDROCK_CALLS, bedrock_response([{"text": "We open at 8."}], "end_turn")])
    backend = create_backend_client(make_settings(provider), client=fake)

    first = await backend.respond(PROMPT, CONVERSATION, make_tools())
    await backend.send_tool_results(first, [ToolResult(call_id=call.call_id, output="ok") for call in first.tool_calls])

    prompts = sent_prompts(provider, fake)
    assert len(prompts) == 2
    for prompt in prompts:
        assert prompt.startswith("Today is Monday, 14 December 2026. The date in the format YYYY-MM-DD is 2026-12-14.")
        assert prompt.endswith(PROMPT)


@pytest.mark.parametrize("provider", ["openai", "bedrock"])
async def test_a_follow_up_request_after_midnight_states_the_new_date(provider, monkeypatch):
    if provider == "openai":
        fake = FakeOpenAIClient([TWO_OPENAI_CALLS, [openai_message("We open at 8.")]])
    else:
        fake = FakeBedrockClient([TWO_BEDROCK_CALLS, bedrock_response([{"text": "We open at 8."}], "end_turn")])
    backend = create_backend_client(make_settings(provider), client=fake)
    monkeypatch.setattr(clock, "now", lambda: datetime(2026, 12, 14, 23, 59))
    first = await backend.respond(PROMPT, CONVERSATION, make_tools())

    monkeypatch.setattr(clock, "now", lambda: datetime(2026, 12, 15, 0, 1))
    await backend.send_tool_results(first, [ToolResult(call_id=call.call_id, output="ok") for call in first.tool_calls])

    first_prompt, follow_up_prompt = sent_prompts(provider, fake)
    assert first_prompt.startswith("Today is Monday, 14 December 2026.")
    assert follow_up_prompt.startswith("Today is Tuesday, 15 December 2026.")
    # The result keeps the prompt without the date sentence, so each request adds the current date once.
    assert follow_up_prompt.count("Today is") == 1


@pytest.mark.parametrize("provider", ["openai", "bedrock"])
async def test_follow_up_requires_one_result_for_each_tool_call(provider):
    backend = create_backend_client(make_settings(provider), client=fake_client_for(provider))
    first = await backend.respond(PROMPT, CONVERSATION, make_tools())
    only_first_call = [ToolResult(call_id=first.tool_calls[0].call_id, output="08:00")]

    with pytest.raises(ValueError, match=first.tool_calls[1].call_id):
        await backend.send_tool_results(first, only_first_call)


@pytest.mark.parametrize("provider", ["openai", "bedrock"])
async def test_follow_up_rejects_a_result_from_the_other_provider(provider):
    other = "bedrock" if provider == "openai" else "openai"
    other_backend = create_backend_client(make_settings(other), client=fake_client_for(other))
    other_result = await other_backend.respond(PROMPT, CONVERSATION, make_tools())
    backend = create_backend_client(make_settings(provider), client=fake_client_for(provider))
    results = [ToolResult(call_id=call.call_id, output="ok") for call in other_result.tool_calls]

    with pytest.raises(ValueError, match="provider"):
        await backend.send_tool_results(other_result, results)


def test_message_rejects_an_unknown_role():
    with pytest.raises(ValueError, match="role"):
        Message(role="system", text="Be brief.")


# ---------------------------------------------------------------------------
# Checks with the real SDK clients. No test opens a network connection:
# botocore's Stubber returns the response before boto3 sends a request, and
# httpx2.MockTransport returns the response inside the process.
# ---------------------------------------------------------------------------


async def test_bedrock_requests_match_the_boto3_service_model():
    import boto3
    from botocore.stub import Stubber

    runtime = boto3.client(
        "bedrock-runtime",
        region_name="us-west-2",
        aws_access_key_id="test-not-real",
        aws_secret_access_key="test-not-real",
    )
    final = bedrock_response([{"text": "We open at 8."}], "end_turn")
    with Stubber(runtime) as stubber:
        # Stubber checks each request and each response against the botocore model of the Converse API.
        stubber.add_response("converse", TWO_BEDROCK_CALLS)
        stubber.add_response("converse", final)
        backend = BedrockBackendClient(make_settings("bedrock"), client=runtime)

        first = await backend.respond(PROMPT, CONVERSATION, make_tools())
        second = await backend.send_tool_results(
            first,
            [
                ToolResult(call_id="tooluse_hours", output={"open": "08:00"}),
                ToolResult(call_id="tooluse_slots", output=[], is_error=False),
            ],
        )
        stubber.assert_no_pending_responses()

    assert [call.name for call in first.tool_calls] == ["get_hours", "find_slots"]
    assert second.text == "We open at 8."


async def test_openai_requests_work_with_the_real_async_openai_client():
    import httpx2 as httpx
    from openai import AsyncOpenAI

    function_calls = {
        "id": "resp_1",
        "object": "response",
        "created_at": 1765700000,
        "status": "completed",
        "model": "gpt-5-mini",
        "output": [
            {"type": "reasoning", "id": "rs_1", "summary": []},
            {
                "type": "function_call",
                "id": "fc_1",
                "call_id": "call_hours",
                "name": "get_hours",
                "arguments": "{\"day\":\"Monday\"}",
                "status": "completed",
            },
            {
                "type": "function_call",
                "id": "fc_2",
                "call_id": "call_slots",
                "name": "find_slots",
                "arguments": "{\"date\":\"2026-12-21\"}",
                "status": "completed",
            },
        ],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
    }
    text_reply = {
        **function_calls,
        "id": "resp_2",
        "output": [
            {
                "type": "message",
                "id": "msg_1",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "We open at 8.", "annotations": []}],
            }
        ],
    }
    replies = [function_calls, text_reply]
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/responses")
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=replies.pop(0))

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    # The handler above returns no openai-processing-ms header. The second handler adds the header.

    def handler_with_header(request: httpx.Request) -> httpx.Response:
        response = handler(request)
        response.headers["openai-processing-ms"] = "432"
        return response

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler_with_header))
    openai_client = AsyncOpenAI(api_key="test-not-real", http_client=http_client, max_retries=0)
    backend = OpenAIBackendClient(make_settings("openai"), client=openai_client)

    first = await backend.respond(PROMPT, CONVERSATION, make_tools())
    second = await backend.send_tool_results(
        first,
        [ToolResult(call_id="call_hours", output={"open": "08:00"}), ToolResult(call_id="call_slots", output=[])],
    )
    await http_client.aclose()

    assert [call.arguments for call in first.tool_calls] == [{"day": "Monday"}, {"date": "2026-12-21"}]
    assert second.text == "We open at 8."
    assert first.provider_latency_ms == 432.0
    assert bodies[0]["parallel_tool_calls"] is True
    assert bodies[0]["tools"][0]["type"] == "function"
    # The follow-up body holds the reasoning item and the two function_call items, then the two output items.
    follow_up_types = [item.get("type") for item in bodies[1]["input"][3:]]
    assert follow_up_types == ["reasoning", "function_call", "function_call", "function_call_output", "function_call_output"]
    assert bodies[1]["input"][7] == {"type": "function_call_output", "call_id": "call_slots", "output": "[]"}


# ---------------------------------------------------------------------------
# A second request after a slow request
# ---------------------------------------------------------------------------


def numbered_sender(delays: list[float], errors: dict[int, str] | None = None):
    """Return send() and the lists of started and cancelled request numbers. Request n waits delays[n - 1]."""
    started: list[int] = []
    cancelled: list[int] = []

    async def send():
        number = len(started) + 1
        started.append(number)
        try:
            await asyncio.sleep(delays[number - 1])
        except asyncio.CancelledError:
            cancelled.append(number)
            raise
        if errors and number in errors:
            raise RuntimeError(errors[number])
        return f"answer {number}"

    return send, started, cancelled


async def test_a_fast_answer_needs_one_request():
    send, started, _ = numbered_sender([0.0])
    answer = await first_answer(send, wait_seconds=0.2)
    assert (answer.value, answer.requests_sent, answer.answer_from) == ("answer 1", 1, 1)
    assert started == [1]


async def test_a_slow_request_is_sent_again_and_the_first_answer_is_used():
    send, started, cancelled = numbered_sender([1.0, 0.01])
    answer = await first_answer(send, wait_seconds=0.05)
    assert (answer.value, answer.requests_sent, answer.answer_from) == ("answer 2", 2, 2)
    await asyncio.sleep(0)
    assert started == [1, 2]
    assert cancelled == [1]


async def test_the_first_request_is_used_when_the_first_request_answers_first():
    send, _, cancelled = numbered_sender([0.1, 1.0])
    answer = await first_answer(send, wait_seconds=0.05)
    assert (answer.value, answer.requests_sent, answer.answer_from) == ("answer 1", 2, 1)
    await asyncio.sleep(0)
    assert cancelled == [2]


async def test_an_error_of_one_request_uses_the_answer_of_the_other_request():
    send, _, _ = numbered_sender([0.1, 0.2], errors={1: "first failed"})
    answer = await first_answer(send, wait_seconds=0.05)
    assert (answer.value, answer.answer_from) == ("answer 2", 2)


async def test_errors_of_both_requests_raise_the_error_of_the_first_request():
    send, _, _ = numbered_sender([0.1, 0.01], errors={1: "first failed", 2: "second failed"})
    with pytest.raises(RuntimeError, match="first failed"):
        await first_answer(send, wait_seconds=0.05)


async def test_a_fast_error_raises_without_a_second_request():
    send, started, _ = numbered_sender([0.0], errors={1: "failed"})
    with pytest.raises(RuntimeError, match="failed"):
        await first_answer(send, wait_seconds=0.2)
    assert started == [1]


async def test_the_default_wait_is_4_seconds():
    assert backend_module.SECOND_REQUEST_AFTER_SECONDS == 4.0


@pytest.mark.parametrize("provider", ["openai", "bedrock"])
async def test_a_slow_provider_request_is_sent_again_with_the_same_body(provider, monkeypatch):
    monkeypatch.setattr(backend_module, "SECOND_REQUEST_AFTER_SECONDS", 0.05)
    if provider == "openai":
        fake = FakeOpenAIClient([TWO_OPENAI_CALLS, [openai_message("late")]], delays=[0.5, 0.0])
        requests = fake.responses.requests
    else:
        fake = FakeBedrockClient([TWO_BEDROCK_CALLS, bedrock_response([{"text": "late"}], "end_turn")], delays=[0.5, 0.0])
        requests = fake.requests
    backend = create_backend_client(make_settings(provider), client=fake)

    result = await backend.respond(PROMPT, CONVERSATION, make_tools())

    assert [call.name for call in result.tool_calls] == ["get_hours", "find_slots"]
    assert (result.requests_sent, result.answer_from) == (2, 2)
    assert len(requests) == 2
    assert requests[0] == requests[1]
    # duration_ms runs from the start of the first request to the answer that the client uses.
    assert 45 <= result.duration_ms < 450


@pytest.mark.parametrize("provider", ["openai", "bedrock"])
async def test_a_fast_provider_request_is_sent_once(provider):
    if provider == "openai":
        fake = FakeOpenAIClient([TWO_OPENAI_CALLS])
        requests = fake.responses.requests
    else:
        fake = FakeBedrockClient([TWO_BEDROCK_CALLS])
        requests = fake.requests
    backend = create_backend_client(make_settings(provider), client=fake)

    result = await backend.respond(PROMPT, CONVERSATION, make_tools())

    assert (result.requests_sent, result.answer_from) == (1, 1)
    assert len(requests) == 1
