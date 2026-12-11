"""Structured LLM layer: mock registry and the Anthropic path with a fake client (no network)."""

from types import SimpleNamespace
from typing import Any, cast

import anthropic
import pytest
from pydantic import BaseModel, SecretStr

from app.core.settings import Settings
from app.llm.structured import (
    MOCK_MODEL_ID,
    AnthropicStructuredLLM,
    LLMError,
    MockStructuredLLM,
    StructuredRequest,
    generate_structured,
    register_mock_responder,
)


class Answer(BaseModel):
    value: str


class Unregistered(BaseModel):
    value: int


def _settings() -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        llm_model="main-model-id",
        llm_light_model="light-model-id",
        anthropic_api_key=SecretStr("test-key"),
    )


class FakeMessages:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    async def parse(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return self.response


def _fake_client(response: Any) -> tuple[anthropic.AsyncAnthropic, FakeMessages]:
    messages = FakeMessages(response)
    return cast(anthropic.AsyncAnthropic, SimpleNamespace(messages=messages)), messages


def _response(parsed: BaseModel | None, stop_reason: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(
        stop_reason=stop_reason,
        parsed_output=parsed,
        usage=SimpleNamespace(input_tokens=120, output_tokens=30),
        model="light-model-id",
    )


async def test_mock_provider_uses_registered_responder() -> None:
    seen: list[StructuredRequest[Any]] = []

    def responder(request: StructuredRequest[Any]) -> BaseModel:
        seen.append(request)
        return Answer(value=f"ok:{request.context['key']}")

    register_mock_responder(Answer, responder)
    result = await generate_structured(
        model="light",
        system="sys",
        user="user text",
        schema=Answer,
        context={"key": "42"},
        llm=MockStructuredLLM(),
    )
    assert result.value == Answer(value="ok:42")
    assert result.model == MOCK_MODEL_ID
    assert result.tokens_in > 0 and result.tokens_out > 0
    assert seen[0].model == "light" and seen[0].user == "user text"


async def test_mock_provider_without_responder_fails() -> None:
    with pytest.raises(LLMError):
        await generate_structured(
            model="main", system="s", user="u", schema=Unregistered, llm=MockStructuredLLM()
        )


async def test_anthropic_provider_maps_roles_and_returns_usage() -> None:
    client, messages = _fake_client(_response(Answer(value="from model")))
    llm = AnthropicStructuredLLM(client, _settings())
    result = await generate_structured(model="light", system="sys", user="u", schema=Answer, llm=llm)
    assert result.value == Answer(value="from model")
    assert (result.tokens_in, result.tokens_out, result.model) == (120, 30, "light-model-id")
    call = messages.calls[0]
    assert call["model"] == "light-model-id"
    assert call["output_format"] is Answer
    assert call["system"] == "sys"
    assert call["messages"] == [{"role": "user", "content": "u"}]
    assert "tool_choice" not in call and "temperature" not in call
    assert llm.model_id("main") == "main-model-id"


@pytest.mark.parametrize(
    ("parsed", "stop_reason"),
    [(None, "end_turn"), (Answer(value="x"), "refusal"), (Answer(value="x"), "max_tokens")],
)
async def test_anthropic_provider_rejects_unusable_responses(
    parsed: BaseModel | None, stop_reason: str
) -> None:
    client, _ = _fake_client(_response(parsed, stop_reason))
    with pytest.raises(LLMError):
        await AnthropicStructuredLLM(client, _settings()).generate(
            StructuredRequest(model="main", system="s", user="u", schema=Answer)
        )
