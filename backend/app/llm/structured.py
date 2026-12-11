"""Structured (schema-validated) LLM calls: `generate_structured(...)` → `StructuredResult[T]`.

Providers (`LLM_PROVIDER`):

- `anthropic`: Anthropic SDK structured outputs (`AsyncAnthropic().messages.parse(output_format=Schema)`,
  i.e. `output_config.format` JSON schema). No forced `tool_choice` (rejected by current Sonnet/Opus models)
  and no sampling parameters. The model id comes from settings (`LLM_MODEL` / `LLM_LIGHT_MODEL`).
- `mock`: deterministic responders registered per schema with `register_mock_responder` (offline tests,
  CI and the keyless demo). A schema without a responder raises `LLMError`.

Task 6 extends `app/llm/` with the chat model; this module stays the one entry point for single-shot
structured calls (extraction, reflection).
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Literal, Protocol

import anthropic
from pydantic import BaseModel

from app.core.logging import get_logger
from app.core.settings import Settings, get_settings

log = get_logger(__name__)

ModelRole = Literal["main", "light"]
MOCK_MODEL_ID = "mock"
DEFAULT_MAX_TOKENS = 16_000


class LLMError(Exception):
    """The model call failed or returned no valid structured output. The message is safe to log."""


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
        try:
            response = await self._client.messages.parse(
                model=model_id,
                max_tokens=DEFAULT_MAX_TOKENS,
                system=request.system,
                messages=[{"role": "user", "content": request.user}],
                output_format=request.schema,
            )
        except anthropic.APIConnectionError as exc:
            raise LLMError("cannot reach the Anthropic API") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("Anthropic API rate limit") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic API error {exc.status_code}") from exc
        except ValueError as exc:  # schema validation of the returned JSON
            raise LLMError(f"invalid structured output: {type(exc).__name__}") from exc

        if response.stop_reason == "refusal":
            raise LLMError("the model declined the request")
        if response.stop_reason == "max_tokens":
            raise LLMError("structured output truncated (max_tokens)")
        value = response.parsed_output
        if value is None:
            raise LLMError("no structured output in the response")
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
) -> StructuredResult[T]:
    """One structured call on the `main` or `light` model; returns the validated value and token usage."""
    request = StructuredRequest(
        model=model, system=system, user=user, schema=schema, context=dict(context or {})
    )
    result = await (llm or get_structured_llm()).generate(request)
    log.info(
        "llm_structured_call",
        schema=schema.__name__,
        model=result.model,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
    )
    return result
