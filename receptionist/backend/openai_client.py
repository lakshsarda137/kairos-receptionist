"""The backend model client for the OpenAI Responses API (BACKEND_PROVIDER=openai).

Format sources
--------------
- Responses API reference (https://developers.openai.com/api/reference/resources/responses/methods/create):
  "instructions": "A system (or developer) message inserted into the model's context."
  "parallel_tool_calls: boolean (default: true) Whether to allow the model to run tool calls in parallel."
  A function tool has the fields type ("function"), name, description, parameters and strict.
- Function calling guide (https://developers.openai.com/api/docs/guides/function-calling):
  "The response `output` array contains an entry with the `type` having a value of `function_call`.
  Each entry with a `call_id` (used later to submit the function result), `name`, and JSON-encoded `arguments`."
  The guide sends each result back as a "function_call_output" item with call_id and output.
  The guide appends the output items of the response to the input list before the follow-up request.
  The guide also says: "any reasoning items returned in model responses with tool calls must also be
  passed back with tool call outputs."
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Sequence

from receptionist.backend import (
    BackendResponseError,
    BackendResult,
    Message,
    ToolCall,
    ToolResult,
    check_follow_up,
    dated_prompt,
    first_answer,
    milliseconds,
)

# The HTTP response header with the processing time at OpenAI in milliseconds.
PROCESSING_HEADER = "openai-processing-ms"
from receptionist.settings import Settings
from receptionist.tools.loader import Tool, ToolSet

PROVIDER = "openai"

log = logging.getLogger(__name__)

# The time in seconds that an idle connection stays open. The default is 5 seconds, and the turns of a call are further apart.
# A new connection added about 0.25 seconds to a request on 19 December 2026.
KEEPALIVE_SECONDS = 600.0


def tool_description(tool: Tool) -> dict[str, Any]:
    """Return the Responses API function tool description for one Tool record.

    strict is False, so the OpenAI API uses the JSON Schema of the tool adapter without changes.
    The function calling guide says that an omitted strict value makes Responses requests
    "attempt to normalize your schema into strict mode when possible". The same guide says of strict mode:
    "All fields in properties must be marked as required." An optional tool argument would then change.
    """
    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description,
        "parameters": dict(tool.parameters),
        "strict": False,
    }


def message_item(message: Message) -> dict[str, str]:
    """Return the Responses API input message for one conversation message."""
    return {"role": message.role, "content": message.text}


def result_item(result: ToolResult) -> dict[str, str]:
    """Return the "function_call_output" input item for one tool result.

    The Responses API reference describes a string output as "A JSON string of the output of the
    function tool call." A string result is sent unchanged. Any other result is encoded as JSON.
    """
    output = result.output if isinstance(result.output, str) else json.dumps(result.output)
    return {"type": "function_call_output", "call_id": result.call_id, "output": output}


class OpenAIBackendClient:
    """Sends backend requests to the OpenAI Responses API with responses.create()."""

    provider = PROVIDER

    def __init__(self, settings: Settings, client: Any = None) -> None:
        self.model = settings.openai_backend_model
        self.reasoning_effort = settings.openai_reasoning_effort
        if client is None:
            # The import is here, so a Bedrock-only setup does not import the OpenAI client.
            import httpx2
            import openai

            # httpx2 is the HTTP library of the OpenAI package. The other two limits are the limits of the OpenAI package.
            limits = httpx2.Limits(max_connections=1000, max_keepalive_connections=100, keepalive_expiry=KEEPALIVE_SECONDS)
            client = openai.AsyncOpenAI(
                api_key=settings.openai_api_key, http_client=openai.DefaultAsyncHttpxClient(limits=limits)
            )
        # The client must have an async method responses.create(), as AsyncOpenAI has.
        self.client = client

    async def warm_up(self) -> None:
        """Open the connection to OpenAI before the first backend request. The request reads the model record and uses no tokens."""
        try:
            await self.client.models.retrieve(self.model)
        except Exception as error:
            log.info("The connection to OpenAI did not open at the start of the call: %s", type(error).__name__)

    async def respond(self, prompt: str, conversation: Sequence[Message], tools: ToolSet, last_instruction: str = "") -> BackendResult:
        """Send the prompt, the conversation and the tool descriptions. Return the response of the backend model."""
        items = [message_item(message) for message in conversation]
        return await self._send(prompt, tools, items, last_instruction)

    async def send_tool_results(self, previous: BackendResult, results: Sequence[ToolResult]) -> BackendResult:
        """Send the earlier input items, the output items of the previous response and one output item per tool call."""
        check_follow_up(PROVIDER, previous, results)
        items = [*previous.exchange, *(result_item(result) for result in results)]
        return await self._send(previous.prompt, previous.tools or ToolSet([]), items)

    async def _send(self, prompt: str, tools: ToolSet, items: list[Any], last_instruction: str = "") -> BackendResult:
        request: dict[str, Any] = {
            "model": self.model,
            "instructions": dated_prompt(prompt),
            "input": [*items, {"role": "developer", "content": last_instruction}] if last_instruction else items,
            # OPENAI_REASONING_EFFORT in .env. Every request of a delegation, the follow-up requests too, sends the same value.
            "reasoning": {"effort": self.reasoning_effort},
            # The default value of store is true: OpenAI saves the response before OpenAI answers. On 19 December 2026,
            # the same request took 2.0 seconds with storage and 1.0 second without storage (8 requests each).
            # No code reads a stored response. Each follow-up request sends every earlier item again.
            "store": False,
        }
        if self.reasoning_effort != "none":
            # Without storage, OpenAI can read the reasoning items of the previous response only in the encrypted form.
            request["include"] = ["reasoning.encrypted_content"]
        if len(tools):
            request["tools"] = [tool_description(tool) for tool in tools]
            # The default value is true. The request states the value, so a later default change does not
            # stop the backend model from returning independent tool calls together (Latency requirement 5).
            request["parallel_tool_calls"] = True

        start = time.perf_counter()
        # with_raw_response returns the HTTP headers and the parsed response. The headers hold the processing time.
        answer = await first_answer(lambda: self.client.responses.with_raw_response.create(**request))
        duration_ms = milliseconds(start, time.perf_counter())
        raw = answer.value
        response = raw.parse()

        output = list(getattr(response, "output", None) or [])
        usage = getattr(response, "usage", None)
        return BackendResult(
            text=read_text(output),
            tool_calls=read_tool_calls(output),
            provider=PROVIDER,
            model=self.model,
            duration_ms=duration_ms,
            provider_latency_ms=processing_ms(raw.headers),
            stop_reason=None,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            reasoning_tokens=getattr(getattr(usage, "output_tokens_details", None), "reasoning_tokens", None),
            requests_sent=answer.requests_sent,
            answer_from=answer.answer_from,
            prompt=prompt,
            tools=tools,
            # The function calling guide appends the output items unchanged before the follow-up request.
            exchange=(*items, *output),
        )


def processing_ms(headers: Any) -> float | None:
    """Return the value of the openai-processing-ms header as a number, or None when the header is missing or not a number."""
    value = headers.get(PROCESSING_HEADER) if headers is not None else None
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


def read_text(output: list[Any]) -> str:
    """Join the text of every "output_text" part of every "message" output item."""
    parts = []
    for item in output:
        if getattr(item, "type", None) != "message":
            continue
        for part in getattr(item, "content", None) or []:
            if getattr(part, "type", None) == "output_text":
                parts.append(getattr(part, "text", ""))
    return "".join(parts)


def read_tool_calls(output: list[Any]) -> tuple[ToolCall, ...]:
    """Return one ToolCall record for each "function_call" output item, in the order of the response."""
    calls = []
    for item in output:
        if getattr(item, "type", None) != "function_call":
            continue
        name = getattr(item, "name", "")
        raw_arguments = getattr(item, "arguments", "") or "{}"
        try:
            arguments = json.loads(raw_arguments)
        except json.JSONDecodeError as error:
            raise BackendResponseError(
                f"The arguments of the function call '{name}' are not valid JSON: {raw_arguments!r}"
            ) from error
        if not isinstance(arguments, dict):
            raise BackendResponseError(f"The arguments of the function call '{name}' are not a JSON object.")
        calls.append(ToolCall(call_id=getattr(item, "call_id"), name=name, arguments=arguments))
    return tuple(calls)
