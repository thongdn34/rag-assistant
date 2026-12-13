"""Structured LLM layer: mock registry and the Anthropic path with a fake client (no network)."""

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast

import anthropic
import httpx2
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

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return self.response


def _fake_client(response: Any) -> tuple[anthropic.AsyncAnthropic, FakeMessages]:
    messages = FakeMessages(response)
    return cast(anthropic.AsyncAnthropic, SimpleNamespace(messages=messages)), messages


def _response(parsed: BaseModel | None, stop_reason: str = "end_turn") -> SimpleNamespace:
    blocks = [] if parsed is None else [SimpleNamespace(type="text", text=parsed.model_dump_json())]
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=blocks,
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
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["output_config"]["format"]["schema"]["required"] == ["value"]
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


def _real_client(handler: Any) -> anthropic.AsyncAnthropic:
    """The real SDK over a fake transport."""
    return anthropic.AsyncAnthropic(
        api_key="test-key",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )


def _message(text: str, stop_reason: str) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "light-model-id",
            "content": [{"type": "text", "text": text}],
            "stop_reason": stop_reason,
            "usage": {"input_tokens": 30_000, "output_tokens": 16_000},
        },
    )


async def _billed(handler: Any) -> list[int]:
    counted: list[int] = []

    async def on_usage(tokens: int) -> None:
        counted.append(tokens)

    llm = AnthropicStructuredLLM(_real_client(handler), _settings())
    with pytest.raises(LLMError):
        await generate_structured(
            model="light", system="s" * 300, user="u" * 600, schema=Answer, llm=llm, on_usage=on_usage
        )
    return counted


@pytest.mark.parametrize(
    ("text", "stop_reason"),
    [
        ('{"value": "cut off', "max_tokens"),
        (json.dumps({"other": 1}), "end_turn"),
        ("Tôi không thể giúp việc này.", "refusal"),
    ],
)
async def test_unusable_but_billed_responses_report_their_usage(text: str, stop_reason: str) -> None:
    assert await _billed(lambda request: _message(text, stop_reason)) == [46_000]


async def test_timeouts_report_an_estimate_and_rejections_nothing() -> None:
    def timeout(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    assert await _billed(timeout) == [300]  # (300 + 600) characters / 3
    refused = {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}
    assert await _billed(lambda request: httpx2.Response(429, json=refused)) == []


async def test_a_cancelled_call_reports_an_estimate() -> None:
    counted: list[int] = []

    async def on_usage(tokens: int) -> None:
        counted.append(tokens)

    async def hang(request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(30)
        raise AssertionError("cancelled before this")

    llm = AnthropicStructuredLLM(_real_client(hang), _settings())
    call = generate_structured(
        model="light", system="s" * 300, user="u" * 600, schema=Answer, llm=llm, on_usage=on_usage
    )
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(call, timeout=0.2)
    assert counted == [300]
