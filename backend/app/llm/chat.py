"""Tool-calling chat model for the agent: provider factory and one streamed LLM turn.

Providers (`LLM_PROVIDER`):

- `anthropic`: `ChatAnthropic(model=LLM_MODEL)`, streamed, `max_tokens=CHAT_MAX_TOKENS`. The Anthropic SDK
  retries 429 (rate limit), 529 (overloaded) and 5xx responses itself with exponential backoff and
  `retry-after` (`max_retries=CHAT_MAX_RETRIES`). No sampling parameters: Claude Sonnet 5.5 rejects a
  non-default `temperature`/`top_p` (langchain-anthropic raises before sending), so the model default is
  used. Adaptive thinking stays on (model default); thinking blocks are kept in the AI message and sent
  back unchanged on the next turn, as the API requires.
- `mock`: `MockChatModel` (`app/llm/mock_chat.py`), deterministic and offline.

`stream_turn(...)` binds the tool catalog (Anthropic tool format: `name`, `description`,
`input_schema`), streams text chunks to a callback and returns the final `AIMessage` with its tool calls
and token usage. Billed tokens reach `on_usage` also when the stream breaks or is cancelled; Anthropic
reports usage only at the end of a stream, so those are estimated.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import anthropic
import httpx2
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, message_chunk_to_message
from langchain_core.runnables import Runnable
from pydantic import SecretStr

from app.core.logging import get_logger
from app.core.settings import Settings, get_settings
from app.llm.mock_chat import MockChatModel
from app.llm.structured import MOCK_MODEL_ID, LLMError, UsageSink, estimate_tokens, report_usage

log = get_logger(__name__)

CHAT_MAX_TOKENS = 8192
"""Per-turn output cap. Adaptive thinking tokens count against it, so it is above a typical answer."""
CHAT_MAX_RETRIES = 2
CHAT_TIMEOUT_SECONDS = 120.0

ToolDefinition = Mapping[str, Any]
"""Anthropic-format tool definition: `{"name", "description", "input_schema"}`."""
TextCallback = Callable[[str], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class ChatModel:
    model: BaseChatModel
    model_id: str
    """Price-table id (`app/audit/cost.py`), `mock` for the mock provider."""


def create_chat_model(
    settings: Settings | None = None,
    *,
    http_async_client: anthropic.DefaultAsyncHttpxClient | None = None,
) -> ChatModel:
    """The configured chat model.

    `http_async_client` (an `anthropic.DefaultAsyncHttpxClient`; the SDK uses `httpx2`, not `httpx`) lets
    tests serve canned Anthropic responses.
    """
    settings = settings or get_settings()
    if settings.llm_provider == "anthropic":
        key = settings.anthropic_api_key
        if key is None:
            raise LLMError("LLM_PROVIDER=anthropic but ANTHROPIC_API_KEY is not set")
        model = ChatAnthropic(
            model_name=settings.llm_model,
            api_key=SecretStr(key.get_secret_value()),
            max_tokens_to_sample=CHAT_MAX_TOKENS,
            streaming=True,
            stream_usage=True,
            max_retries=CHAT_MAX_RETRIES,
            timeout=CHAT_TIMEOUT_SECONDS,
            http_async_client=http_async_client,
            stop=None,
        )
        return ChatModel(model=model, model_id=settings.llm_model)
    return ChatModel(model=MockChatModel(), model_id=MOCK_MODEL_ID)


@dataclass(frozen=True, slots=True)
class TurnResult:
    message: AIMessage
    text: str
    tokens_in: int
    tokens_out: int
    stop_reason: str | None


def _bind(
    model: BaseChatModel, tools: Sequence[ToolDefinition], allow_tools: bool
) -> Runnable[LanguageModelInput, BaseMessage]:
    if not tools:
        return model
    # `tool_choice: none` keeps the definitions (the history contains tool_use blocks) but forbids calls.
    choice: Any = None if allow_tools else {"type": "none"}
    return model.bind_tools([dict(tool) for tool in tools], tool_choice=choice)


def _estimate_interrupted(
    messages: Sequence[BaseMessage],
    tools: Sequence[ToolDefinition],
    partial: AIMessageChunk | None,
    error: BaseException,
) -> int:
    """Tokens a turn that did not finish was probably billed for; 0 when the model never ran (refused
    request, no connection)."""
    maybe_sent = isinstance(
        error,
        asyncio.CancelledError
        | anthropic.APITimeoutError
        | httpx2.ReadTimeout
        | httpx2.ReadError
        | httpx2.RemoteProtocolError,
    )
    if partial is None and not maybe_sent:
        return 0
    sent = [str(message.content) for message in messages]
    sent.append(json.dumps([dict(tool) for tool in tools], ensure_ascii=False))
    received = "" if partial is None else f"{partial.content}{partial.tool_call_chunks}"
    return estimate_tokens(*sent, received)


async def stream_turn(
    model: BaseChatModel,
    messages: Sequence[BaseMessage],
    *,
    tools: Sequence[ToolDefinition] = (),
    allow_tools: bool = True,
    on_text: TextCallback | None = None,
    on_usage: UsageSink | None = None,
) -> TurnResult:
    """One LLM call: stream text deltas to `on_text`, return the merged message and token usage."""
    runnable = _bind(model, tools, allow_tools)
    merged: AIMessageChunk | None = None
    try:
        async for chunk in runnable.astream(list(messages)):
            if not isinstance(chunk, AIMessageChunk):
                continue
            merged = chunk if merged is None else merged + chunk
            text = str(chunk.text)
            if text and on_text is not None:
                await on_text(text)
    except BaseException as exc:
        await report_usage(on_usage, _estimate_interrupted(messages, tools, merged, exc))
        raise
    if merged is None:
        raise LLMError("the model returned an empty stream")
    final = message_chunk_to_message(merged)
    if not isinstance(final, AIMessage):  # pragma: no cover - AIMessageChunk always maps to AIMessage
        raise LLMError("unexpected message type from the model")
    if not allow_tools and (final.tool_calls or final.invalid_tool_calls):
        log.warning("tool_calls_ignored", count=len(final.tool_calls) + len(final.invalid_tool_calls))
        content = final.content
        if isinstance(content, list):
            content = [
                block
                for block in content
                if not (isinstance(block, dict) and block.get("type") == "tool_use")  # pyright: ignore[reportUnknownMemberType]
            ]
        update: dict[str, Any] = {"tool_calls": [], "invalid_tool_calls": [], "content": content}
        final = final.model_copy(update=update)
    usage = final.usage_metadata
    if usage:
        await report_usage(on_usage, int(usage["input_tokens"]) + int(usage["output_tokens"]))
    stop_reason = final.response_metadata.get("stop_reason")
    return TurnResult(
        message=final,
        text=str(final.text),
        tokens_in=int(usage["input_tokens"]) if usage else 0,
        tokens_out=int(usage["output_tokens"]) if usage else 0,
        stop_reason=str(stop_reason) if stop_reason is not None else None,
    )
