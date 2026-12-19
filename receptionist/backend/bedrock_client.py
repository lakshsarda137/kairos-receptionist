"""The backend model client for the Amazon Bedrock Converse API (BACKEND_PROVIDER=bedrock).

During development, the backend model can be the open-weight model on Amazon Bedrock (PRD, Measurement 5).
The setting BEDROCK_BACKEND_MODEL holds the Bedrock model ID.

Format sources
--------------
- Converse API reference (https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html):
  the request has modelId, messages, system and toolConfig. The response has output.message, stopReason
  and metrics.latencyMs. The stopReason values include "end_turn" and "tool_use".
- Client-side tool use guide (https://docs.aws.amazon.com/bedrock/latest/userguide/tool-use-client-side.html):
  toolConfig is {"tools": [{"toolSpec": {"name", "description", "inputSchema": {"json": schema}}}]}.
  A tool request is a content block {"toolUse": {"toolUseId", "name", "input"}}.
  A tool result is a content block {"toolResult": {"toolUseId", "content": [{"json": ...}], "status"}}
  in a message with the role "user". The guide example appends the assistant message of the response
  to the messages before the follow-up request. The status of a failed tool is "error".
- ToolResultContentBlock reference
  (https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_ToolResultContentBlock.html):
  "json": "A tool result that is JSON format data." "text": "A tool result that is text."

The Converse API has no request parameter for parallel tool calls. A response can hold several
toolUse blocks; the guide example reads every content block of the response.
The AWS documentation gives no example with several tool results. The follow-up request puts every
tool result in one user message, because one assistant message with several toolUse blocks is
followed by one user message.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Sequence

from receptionist.backend import (
    BackendResponseError,
    BackendResult,
    Message,
    ToolCall,
    ToolResult,
    as_mapping,
    check_follow_up,
    dated_prompt,
    first_answer,
    milliseconds,
)
from receptionist.settings import Settings
from receptionist.tools.loader import Tool, ToolSet

PROVIDER = "bedrock"


def tool_description(tool: Tool) -> dict[str, Any]:
    """Return the Converse API toolSpec entry for one Tool record."""
    return {
        "toolSpec": {
            "name": tool.name,
            "description": tool.description,
            "inputSchema": {"json": dict(tool.parameters)},
        }
    }


def message_list(conversation: Sequence[Message]) -> list[dict[str, Any]]:
    """Return the Converse API messages for the conversation.

    Two or more consecutive messages with the same role become one message with one text block per message.
    The call transcript can hold two caller messages in a row, and a Converse message can hold several content blocks.
    """
    messages: list[dict[str, Any]] = []
    for message in conversation:
        block = {"text": message.text}
        if messages and messages[-1]["role"] == message.role:
            messages[-1]["content"].append(block)
        else:
            messages.append({"role": message.role, "content": [block]})
    return messages


def result_block(result: ToolResult) -> dict[str, Any]:
    """Return the toolResult content block for one tool result.

    A dict result is sent as a "json" block. A string result is sent as a "text" block.
    Any other result, for example a list, is encoded as JSON text in a "text" block.
    The text block is used for a list because the AWS documentation does not say that every model accepts
    a JSON value other than an object in a "json" block.
    """
    if isinstance(result.output, dict):
        content = {"json": result.output}
    elif isinstance(result.output, str):
        content = {"text": result.output}
    else:
        content = {"text": json.dumps(result.output)}
    return {
        "toolResult": {
            "toolUseId": result.call_id,
            "content": [content],
            "status": "error" if result.is_error else "success",
        }
    }


def create_bedrock_runtime_client(settings: Settings) -> Any:
    """Create the boto3 bedrock-runtime client from the AWS_PROFILE and AWS_REGION settings."""
    # The import is here, so an OpenAI-only setup does not import boto3.
    import boto3

    session = boto3.Session(profile_name=settings.aws_profile or None, region_name=settings.aws_region or None)
    return session.client("bedrock-runtime")


class BedrockBackendClient:
    """Sends backend requests to the Amazon Bedrock Converse API with converse()."""

    provider = PROVIDER

    def __init__(self, settings: Settings, client: Any = None) -> None:
        self.model = settings.bedrock_backend_model
        # The client must have a method converse(), as the boto3 bedrock-runtime client has.
        self.client = client if client is not None else create_bedrock_runtime_client(settings)

    async def respond(self, prompt: str, conversation: Sequence[Message], tools: ToolSet, last_instruction: str = "") -> BackendResult:
        """Send the prompt, the conversation and the tool descriptions. Return the response of the backend model."""
        return await self._send(prompt, tools, message_list(conversation), last_instruction)

    async def send_tool_results(self, previous: BackendResult, results: Sequence[ToolResult]) -> BackendResult:
        """Send the earlier messages, the assistant message of the previous response and one user message with every tool result."""
        check_follow_up(PROVIDER, previous, results)
        results_message = {"role": "user", "content": [result_block(result) for result in results]}
        messages = [*previous.exchange, results_message]
        # The follow-up request sends toolConfig again, because the messages hold toolUse and toolResult blocks.
        return await self._send(previous.prompt, previous.tools or ToolSet([]), messages)

    async def _send(self, prompt: str, tools: ToolSet, messages: list[dict[str, Any]], last_instruction: str = "") -> BackendResult:
        system = dated_prompt(f"{prompt}\n\n{last_instruction}" if last_instruction else prompt)
        request: dict[str, Any] = {"modelId": self.model, "messages": messages, "system": [{"text": system}]}
        if len(tools):
            request["toolConfig"] = {"tools": [tool_description(tool) for tool in tools]}

        start = time.perf_counter()
        # boto3 sends the request and waits for the response. A worker thread runs the boto3 call,
        # so the wait does not stop other tasks on the event loop.
        answer = await first_answer(lambda: asyncio.to_thread(self.client.converse, **request))
        duration_ms = milliseconds(start, time.perf_counter())
        response = answer.value

        response = as_mapping(response)
        output_message = as_mapping(as_mapping(response.get("output", {})).get("message"))
        content = list(output_message.get("content") or [])
        latency = as_mapping(response.get("metrics") or {}).get("latencyMs")
        usage = as_mapping(response.get("usage") or {})

        return BackendResult(
            text="".join(block["text"] for block in content if "text" in block),
            tool_calls=read_tool_calls(content),
            provider=PROVIDER,
            model=self.model,
            duration_ms=duration_ms,
            provider_latency_ms=float(latency) if latency is not None else None,
            stop_reason=response.get("stopReason"),
            input_tokens=usage.get("inputTokens"),
            output_tokens=usage.get("outputTokens"),
            requests_sent=answer.requests_sent,
            answer_from=answer.answer_from,
            prompt=prompt,
            tools=tools,
            # The client-side tool use guide appends the assistant message before the follow-up request.
            exchange=(*messages, dict(output_message)),
        )


def read_tool_calls(content: list[Any]) -> tuple[ToolCall, ...]:
    """Return one ToolCall record for each toolUse block, in the order of the response."""
    calls = []
    for block in content:
        if "toolUse" not in block:
            continue
        tool_use = as_mapping(block["toolUse"])
        arguments = tool_use.get("input") or {}
        if not isinstance(arguments, dict):
            raise BackendResponseError(f"The input of the toolUse block '{tool_use.get('name')}' is not a JSON object.")
        calls.append(ToolCall(call_id=tool_use["toolUseId"], name=tool_use["name"], arguments=dict(arguments)))
    return tuple(calls)
