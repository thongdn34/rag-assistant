"""Structured (schema-validated) LLM calls: `generate_structured(...)` → `StructuredResult[T]`.

Providers (`LLM_PROVIDER`):

- `anthropic`: Anthropic SDK structured outputs (`AsyncAnthropic().messages.create` with an
  `output_config.format` JSON schema; validated here rather than by `messages.parse`, which drops the
  response, and with it the billed usage, when the JSON is invalid or truncated). No forced `tool_choice`
  (rejected by current Sonnet/Opus models) and no sampling parameters. The model id comes from settings
  (`LLM_MODEL` / `LLM_LIGHT_MODEL`).
- `mock`: deterministic responders registered per schema with `register_mock_responder` (offline tests,
  CI and the keyless demo). A schema without a responder raises `LLMError`.

Task 6 extends `app/llm/` with the chat model; this module stays the one entry point for single-shot
structured calls (extraction, reflection).

Billed tokens reach `on_usage` however the call ends: success, an unusable response, a timeout or a
cancellation (the last two as an estimate of the input, the response never arrived).
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Literal, Protocol

import anthropic
from pydantic import BaseModel, ValidationError

from app.core.logging import get_logger
from app.core.settings import Settings, get_settings

log = get_logger(__name__)

ModelRole = Literal["main", "light"]
MOCK_MODEL_ID = "mock"
DEFAULT_MAX_TOKENS = 16_000


class LLMError(Exception):
    """The model call failed or returned no valid structured output. The message is safe to log."""

    def __init__(self, message: str, *, tokens: int = 0) -> None:
        super().__init__(message)
        self.tokens = tokens
        """Tokens billed for the failed call (0 when the API did not run the model)."""


UsageSink = Callable[[int], Awaitable[None]]
"""Receives the billed tokens of one model call."""


def estimate_tokens(*texts: str) -> int:
    """Rough token count for a call whose usage never arrived (Vietnamese runs about 3 characters a token)."""
    return sum(len(text) for text in texts) // 3


async def report_usage(on_usage: UsageSink | None, tokens: int) -> None:
    """Hand `tokens` to `on_usage`; a failure is logged and never replaces the call's own outcome."""
    if on_usage is None or tokens <= 0:
        return
    try:
        await on_usage(tokens)
    except Exception:
        log.exception("llm_usage_not_recorded", tokens=tokens)


@dataclass(frozen=True, slots=True)
class StructuredResult[T: BaseModel]:
    value: T
    tokens_in: int
    tokens_out: int
    model: str
    """Model id that produced the value (`mock` for the mock provider)."""


@dataclass(frozen=True, slots=True)
class StructuredRequest[T: BaseModel]:
    model: ModelRole
    system: str
    user: str
    schema: type[T]
    context: Mapping[str, str] = field(default_factory=lambda: {})
    """Caller metadata (ids, hashes) for mock responders and logs. Never sent to the model."""


class StructuredLLM(Protocol):
    async def generate[T: BaseModel](self, request: StructuredRequest[T]) -> StructuredResult[T]: ...


# --- mock provider -------------------------------------------------------------------------------

MockResponder = Callable[[StructuredRequest[Any]], BaseModel]
_MOCK_RESPONDERS: dict[type[BaseModel], MockResponder] = {}


def register_mock_responder(schema: type[BaseModel], responder: MockResponder) -> None:
    """Register the deterministic mock answer for `schema` (replaces a previous registration)."""
    _MOCK_RESPONDERS[schema] = responder


def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class MockStructuredLLM:
    async def generate[T: BaseModel](self, request: StructuredRequest[T]) -> StructuredResult[T]:
        responder = _MOCK_RESPONDERS.get(request.schema)
        if responder is None:
            raise LLMError(f"no mock responder registered for {request.schema.__name__}")
        raw = responder(request)
        value = request.schema.model_validate(raw.model_dump())
        return StructuredResult(
            value=value,
            tokens_in=_approx_tokens(request.system) + _approx_tokens(request.user),
            tokens_out=_approx_tokens(json.dumps(value.model_dump(mode="json"), ensure_ascii=False)),
            model=MOCK_MODEL_ID,
        )


# --- anthropic provider --------------------------------------------------------------------------


class AnthropicStructuredLLM:
    """Structured outputs through the Anthropic SDK. `client` is injectable (tests pass a fake)."""

    def __init__(self, client: anthropic.AsyncAnthropic, settings: Settings) -> None:
        self._client = client
        self._settings = settings

    def model_id(self, role: ModelRole) -> str:
        return self._settings.llm_model if role == "main" else self._settings.llm_light_model

    async def generate[T: BaseModel](self, request: StructuredRequest[T]) -> StructuredResult[T]:
        model_id = self.model_id(request.model)
        schema = anthropic.transform_schema(request.schema)
        try:
            response = await self._client.messages.create(
                model=model_id,
                max_tokens=DEFAULT_MAX_TOKENS,
                system=request.system,
                messages=[{"role": "user", "content": request.user}],
                output_config={"format": {"type": "json_schema", "schema": schema}},
            )
        except anthropic.APITimeoutError as exc:  # sent, so possibly billed
            raise LLMError(
                "the Anthropic API timed out", tokens=estimate_tokens(request.system, request.user)
            ) from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("cannot reach the Anthropic API") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("Anthropic API rate limit") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic API error {exc.status_code}") from exc

        tokens = response.usage.input_tokens + response.usage.output_tokens
        if response.stop_reason == "refusal":
            raise LLMError("the model declined the request", tokens=tokens)
        if response.stop_reason == "max_tokens":
            raise LLMError("structured output truncated (max_tokens)", tokens=tokens)
        text = next((block.text for block in response.content if block.type == "text"), None)
        if text is None:
            raise LLMError("no structured output in the response", tokens=tokens)
        try:
            value = request.schema.model_validate_json(text)
        except ValidationError as exc:
            raise LLMError(f"invalid structured output: {type(exc).__name__}", tokens=tokens) from exc
        return StructuredResult(
            value=value,
            tokens_in=response.usage.input_tokens,
            tokens_out=response.usage.output_tokens,
            model=response.model,
        )


# --- factory -------------------------------------------------------------------------------------


@lru_cache
def get_structured_llm() -> StructuredLLM:
    settings = get_settings()
    if settings.llm_provider == "anthropic":
        key = settings.anthropic_api_key
        if key is None:
            raise LLMError("LLM_PROVIDER=anthropic but ANTHROPIC_API_KEY is not set")
        client = anthropic.AsyncAnthropic(api_key=key.get_secret_value())
        return AnthropicStructuredLLM(client, settings)
    return MockStructuredLLM()


async def generate_structured[T: BaseModel](
    *,
    model: ModelRole,
    system: str,
    user: str,
    schema: type[T],
    context: Mapping[str, str] | None = None,
    llm: StructuredLLM | None = None,
    on_usage: UsageSink | None = None,
) -> StructuredResult[T]:
    """One structured call on the `main` or `light` model; returns the validated value and token usage."""
    request = StructuredRequest(
        model=model, system=system, user=user, schema=schema, context=dict(context or {})
    )
    try:
        result = await (llm or get_structured_llm()).generate(request)
    except LLMError as exc:
        await report_usage(on_usage, exc.tokens)
        raise
    except asyncio.CancelledError:  # e.g. the reflection timeout: the request is already out
        await report_usage(on_usage, estimate_tokens(system, user))
        raise
    await report_usage(on_usage, result.tokens_in + result.tokens_out)
    log.info(
        "llm_structured_call",
        schema=schema.__name__,
        model=result.model,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
    )
    return result
