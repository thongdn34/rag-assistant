"""The fingerprint of what the eval cases send the model."""

import pytest

from app.agent import prompts
from app.contracts import service as contracts
from app.core import fencing
from app.core.settings import Settings, get_settings
from app.evals.fingerprint import fingerprint, model_inputs


async def test_it_is_stable_and_ignores_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    first = await fingerprint()
    monkeypatch.setenv("LLM_MODEL", "some-other-model")
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    get_settings.cache_clear()
    assert await fingerprint() == first
    assert len(first) == 64


async def test_it_covers_every_tool_the_agent_binds() -> None:
    from app.agent.tools import llm_tool_name
    from app.policy import TOOL_NAMES

    names = {tool["name"] for tool in (await model_inputs())["tools"]}
    assert names == {llm_tool_name(name) for name in TOOL_NAMES}


@pytest.mark.parametrize(
    ("target", "attribute"),
    [
        (prompts, "SYSTEM_PROMPT"),
        (prompts, "SKILLS_INTRO"),
        (prompts, "STEP_LIMIT_NOTE"),
        (fencing, "UNTRUSTED_NOTICE"),
        (contracts, "SYSTEM"),
    ],
)
async def test_a_changed_instruction_changes_it(
    monkeypatch: pytest.MonkeyPatch, target: object, attribute: str
) -> None:
    before = await fingerprint()
    monkeypatch.setattr(target, attribute, getattr(target, attribute) + " Also do this.")
    assert await fingerprint() != before


async def test_a_changed_tool_description_changes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp.server.fastmcp import FastMCP

    before = await fingerprint()
    original = FastMCP.list_tools

    async def changed(self: FastMCP) -> list:  # type: ignore[type-arg]
        tools = await original(self)
        return [tool.model_copy(update={"description": f"{tool.description} (new)"}) for tool in tools]

    monkeypatch.setattr(FastMCP, "list_tools", changed)
    assert await fingerprint() != before


async def test_a_changed_default_model_changes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    before = await fingerprint()
    for name in ("llm_model", "llm_light_model"):
        with monkeypatch.context() as patch:
            patch.setattr(Settings.model_fields[name], "default", "claude-next")
            assert await fingerprint() != before
