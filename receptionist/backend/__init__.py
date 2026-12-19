"""The shared records of the backend model client and the function that selects the provider module.

The backend model is the text model that chooses tool calls for GPT-Live. The setting
BACKEND_PROVIDER in .env selects the provider module:

- "openai": receptionist/backend/openai_client.py sends the request to the OpenAI Responses API.
- "bedrock": receptionist/backend/bedrock_client.py sends the request to the Amazon Bedrock Converse API.

The two provider modules return a BackendResult record. A BackendResult record has reply text,
a tuple of ToolCall records, or reply text and ToolCall records.
The two provider modules allow the backend model to return several tool calls in one response
(PRD, Latency requirement 5).

Use of a backend client
-----------------------
1. create_backend_client() returns the client for the provider in BACKEND_PROVIDER.
2. client.respond(prompt, conversation, tools) sends the first request and returns a BackendResult record.
   The optional argument last_instruction is an instruction after the conversation. The OpenAI client sends a
   developer message. The Converse API has no such role, so the Bedrock client puts the instruction at the end of the system prompt.
3. When result.tool_calls is not empty, the delegation runner runs every tool call.
   The delegation runner then calls client.send_tool_results(result, tool_results).
   send_tool_results() sends the follow-up request and returns a new BackendResult record.

4. A client can have the method warm_up(). The delegation runner calls warm_up() at the start of each call.
   The OpenAI client then opens the connection. The Bedrock client has no such method.

Date in each request
--------------------
Each provider module puts the current weekday and date before the prompt of every request.
dated_prompt() writes the date sentences. The backend model gets no other source of the date.

Time of each request
--------------------
Each BackendResult record has duration_ms: the time in milliseconds from the start of the provider
request to the end of the provider response, measured by the server clock. The tool delay in the
PRD runs from the delegation event to the result that the server sends. The delegation runner can
write duration_ms to the call log, so the call log shows the part of the tool delay that the backend
model caused. The Bedrock response reports metrics.latencyMs; the record stores the value in
provider_latency_ms. The OpenAI response has the HTTP header openai-processing-ms: the processing time
at OpenAI in milliseconds. The record stores the header value in provider_latency_ms. The difference
between duration_ms and provider_latency_ms is the time outside the processing of the provider,
for example the network time.

A second request after a slow request
-------------------------------------
first_answer() sends a request. When the request has no answer after SECOND_REQUEST_AFTER_SECONDS,
first_answer() sends the same request again. first_answer() uses the first answer that arrives and
cancels the other request. A backend request runs no tool: the delegation runner runs the tool calls
of the one result that the client returns. So no tool runs twice. The cancelled OpenAI request stops
at once. A Bedrock request runs in a worker thread, which cannot stop; first_answer() ignores the
answer of the thread. The provider can still charge for the tokens of the second request.
requests_sent and answer_from in the BackendResult record say how many requests the client sent and
which request gave the answer. duration_ms runs from the start of the first request to the answer.

Tokens of each request
----------------------
Each BackendResult record has input_tokens, output_tokens and reasoning_tokens from the usage field
of the provider response. The OpenAI Responses API reports usage.input_tokens, usage.output_tokens
and usage.output_tokens_details.reasoning_tokens. The output tokens include the reasoning tokens.
The Bedrock Converse API reports usage.inputTokens and usage.outputTokens and no reasoning tokens, so
reasoning_tokens is None for Bedrock. A value is None when the response has no usage field.
"""

from __future__ import annotations

import asyncio
import importlib
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Generic, Mapping, Protocol, Sequence, TypeVar

from receptionist import clock
from receptionist.settings import BACKEND_PROVIDERS, Settings, get_settings
from receptionist.tools.loader import ToolSet

MESSAGE_ROLES = ("user", "assistant")

# The class name of the client in each provider module, keyed by the BACKEND_PROVIDER value.
PROVIDER_MODULES = {
    "openai": ("receptionist.backend.openai_client", "OpenAIBackendClient"),
    "bedrock": ("receptionist.backend.bedrock_client", "BedrockBackendClient"),
}


class BackendResponseError(Exception):
    """The provider response has a form that the backend model client cannot read."""


@dataclass(frozen=True)
class Message:
    """One turn of the call transcript: the caller ("user") or the receptionist ("assistant") and the words."""

    role: str
    text: str

    def __post_init__(self) -> None:
        if self.role not in MESSAGE_ROLES:
            raise ValueError(
                f"A conversation message has the role '{self.role}'. The accepted roles are 'user' and 'assistant'. "
                "The backend model client sends the prompt as a separate field."
            )


@dataclass(frozen=True)
class ToolCall:
    """One tool call from the backend model: the call ID from the provider, the tool name and the arguments."""

    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    """The result of one tool call, for the follow-up request.

    call_id is the call_id of the ToolCall record. output is a value that the json module can encode.
    is_error is True when the tool function raised an error. In the error case, output is the error message.
    """

    call_id: str
    output: Any
    is_error: bool = False


@dataclass(frozen=True)
class BackendResult:
    """The response of the backend model to one request.

    text is the reply text. text is an empty string when the backend model returned no text.
    tool_calls holds every tool call of the response, in the order of the response.
    duration_ms is the time of the provider request in milliseconds, measured by the server clock.
    provider_latency_ms is the latency that the provider reported, or None.
    stop_reason is the stop reason that the provider reported, or None.
    input_tokens, output_tokens and reasoning_tokens are the token counts that the provider reported, or None.
    requests_sent is 2 when first_answer() sent the request a second time. answer_from is the number of the request that gave the answer.

    The fields prompt, tools and exchange store the request for send_tool_results().
    exchange holds the provider-format conversation items, followed by the output items of the response.
    """

    text: str
    tool_calls: tuple[ToolCall, ...]
    provider: str
    model: str
    duration_ms: float
    provider_latency_ms: float | None = None
    stop_reason: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    requests_sent: int = 1
    answer_from: int = 1
    prompt: str = field(default="", repr=False, compare=False)
    tools: ToolSet | None = field(default=None, repr=False, compare=False)
    exchange: tuple[Any, ...] = field(default=(), repr=False, compare=False)

    @property
    def has_tool_calls(self) -> bool:
        """True when the backend model requested at least one tool call."""
        return bool(self.tool_calls)


class BackendClient(Protocol):
    """The two methods that every provider module defines."""

    provider: str

    async def respond(self, prompt: str, conversation: Sequence[Message], tools: ToolSet, last_instruction: str = "") -> BackendResult:
        """Send the prompt, the conversation and the tool descriptions. Return the response of the backend model.

        last_instruction is one more instruction for this request only. A follow-up request does not repeat the instruction.
        """
        ...

    async def send_tool_results(self, previous: BackendResult, results: Sequence[ToolResult]) -> BackendResult:
        """Send the tool results for the tool calls of the previous result. Return the next response."""
        ...


def create_backend_client(settings: Settings | None = None, client: Any = None) -> BackendClient:
    """Return the backend client for the provider in the setting BACKEND_PROVIDER.

    settings defaults to get_settings(). Tests pass a Settings record, so the tests need no .env file.
    client is the provider SDK client. Tests pass a fake client, so no test opens a network connection.
    When client is None, the provider module creates the SDK client from the settings.
    """
    if settings is None:
        settings = get_settings()
    provider = settings.backend_provider
    if provider not in PROVIDER_MODULES:
        raise ValueError(
            f"The setting BACKEND_PROVIDER is '{provider}'. The accepted values are: {', '.join(BACKEND_PROVIDERS)}."
        )
    module_name, class_name = PROVIDER_MODULES[provider]
    # The provider module is imported here, so the program imports only the SDK of the selected provider.
    module = importlib.import_module(module_name)
    return getattr(module, class_name)(settings, client=client)


def check_follow_up(provider: str, previous: BackendResult, results: Sequence[ToolResult]) -> None:
    """Raise ValueError when the results do not match the tool calls of the previous result one to one.

    OpenAI function calling guide: "If you continue the conversation, return a result for each call."
    (https://developers.openai.com/api/docs/guides/function-calling).
    """
    if previous.provider != provider:
        raise ValueError(
            f"The previous result comes from the provider '{previous.provider}'. "
            f"The {provider} backend client accepts only a result from the provider '{provider}'."
        )
    call_ids = [call.call_id for call in previous.tool_calls]
    result_ids = [result.call_id for result in results]
    missing = [call_id for call_id in call_ids if call_id not in result_ids]
    unknown = [call_id for call_id in result_ids if call_id not in call_ids]
    duplicated = sorted({call_id for call_id in result_ids if result_ids.count(call_id) > 1})
    problems = []
    if missing:
        problems.append(f"no result for the tool call IDs {', '.join(missing)}")
    if unknown:
        problems.append(f"results for unknown tool call IDs {', '.join(unknown)}")
    if duplicated:
        problems.append(f"more than one result for the tool call IDs {', '.join(duplicated)}")
    if problems:
        raise ValueError("The tool results do not match the tool calls: " + "; ".join(problems) + ".")


def dated_prompt(prompt: str) -> str:
    """Return the date sentences of clock.date_line(), an empty line and the prompt.

    Each provider module calls dated_prompt() for every request, including each follow-up request.
    The backend model then knows the weekday and the date, so the backend model can work out a date
    such as "next Tuesday". A BackendResult record keeps the prompt without the date sentences,
    so a follow-up request after midnight states the new date once.
    """
    return clock.date_line() + "\n\n" + prompt


def milliseconds(start: float, end: float) -> float:
    """Return the time from start to end in milliseconds. start and end are time.perf_counter() values."""
    return (end - start) * 1000.0


def as_mapping(value: Any) -> Mapping[str, Any]:
    """Return the value when the value is a dict. Raise BackendResponseError for any other value."""
    if not isinstance(value, Mapping):
        raise BackendResponseError(f"The provider response has a {type(value).__name__} where a JSON object is expected.")
    return value


# The time without an answer after which first_answer() sends the same request again.
SECOND_REQUEST_AFTER_SECONDS = 4.0

T = TypeVar("T")


@dataclass(frozen=True)
class Answer(Generic[T]):
    """The answer that first_answer() uses: the value, the number of requests sent and the number of the answering request."""

    value: T
    requests_sent: int
    answer_from: int


def _read_exception(task: asyncio.Future) -> None:
    # Reads the exception of a request that first_answer() did not use, so asyncio logs no "never retrieved" warning.
    if not task.cancelled():
        task.exception()


async def first_answer(send: Callable[[], Awaitable[T]], wait_seconds: float | None = None) -> Answer[T]:
    """Call send(). When send() has no answer after wait_seconds, call send() again. Return the first answer.

    wait_seconds defaults to SECOND_REQUEST_AFTER_SECONDS. An error is not an answer: when one request
    fails, first_answer() waits for the other request. When both requests fail, first_answer() raises
    the error of the first request. first_answer() cancels the request that it does not use.
    """
    if wait_seconds is None:
        wait_seconds = SECOND_REQUEST_AFTER_SECONDS
    first = asyncio.ensure_future(send())
    numbers = {first: 1}
    try:
        done, _ = await asyncio.wait({first}, timeout=wait_seconds)
        if done:
            return Answer(value=first.result(), requests_sent=1, answer_from=1)
        second = asyncio.ensure_future(send())
        numbers[second] = 2
        pending = {first, second}
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in sorted(done, key=lambda item: numbers[item]):
                if task.exception() is None:
                    return Answer(value=task.result(), requests_sent=2, answer_from=numbers[task])
        raise first.exception()
    finally:
        for task in numbers:
            if not task.done():
                task.cancel()
            task.add_done_callback(_read_exception)
