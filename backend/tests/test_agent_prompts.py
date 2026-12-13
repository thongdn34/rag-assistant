"""LLM-facing tool names and system prompt rendering."""

import re
import uuid
from datetime import date

import pytest

from app.agent.graph import tool_summary
from app.agent.prompts import (
    COMPANY_NAME,
    NOT_OFFICIAL_TEMPLATE,
    SYSTEM_PROMPT_VERSION,
    UserProfile,
    render_system_prompt,
    repair_note,
)
from app.agent.tools import McpResult, ToolInfo, canonical_from_llm, llm_tool_name
from app.learning import RetrievedExperience, RetrievedSkill
from app.policy import TOOLS

LLM_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def test_every_registered_tool_round_trips_through_its_llm_name() -> None:
    for canonical in TOOLS:
        name = llm_tool_name(canonical)
        assert LLM_NAME.match(name), name
        assert canonical_from_llm(name) == canonical
    assert llm_tool_name("docs.search") == "docs__search"
    assert llm_tool_name("project.create_rfi") == "project__create_rfi"


@pytest.mark.parametrize("name", ["docs.search", "docs_search", "docs__nope", "nope__search", "", "__"])
def test_unknown_llm_names_map_to_none(name: str) -> None:
    assert canonical_from_llm(name) is None


def test_bad_canonical_names_are_rejected() -> None:
    with pytest.raises(ValueError):
        llm_tool_name("docs")
    with pytest.raises(ValueError):
        llm_tool_name("docs.has space")


def test_tool_definition_is_anthropic_format() -> None:
    info = ToolInfo("hr.get_salary", "Tra lương", {"type": "object", "properties": {}})
    assert info.definition() == {
        "name": "hr__get_salary",
        "description": "Tra lương",
        "input_schema": {"type": "object", "properties": {}},
    }


def _profile(projects: tuple[str, ...] = ("MHC-A",)) -> UserProfile:
    return UserProfile(
        full_name="Nguyễn Văn An",
        username="an.nguyen",
        role="engineer",
        department="Khối Xây dựng",
        project_codes=projects,
        today=date(2026, 12, 11),
    )


def test_system_prompt_has_profile_and_rules_without_learning_blocks() -> None:
    prompt = render_system_prompt(_profile())
    assert SYSTEM_PROMPT_VERSION
    assert COMPANY_NAME in prompt
    assert "Name: Nguyễn Văn An (an.nguyen)" in prompt
    assert "Department: Khối Xây dựng" in prompt
    assert "Projects: MHC-A" in prompt
    assert "Today: 2026-12-11" in prompt
    assert "exactly one (MHC-A)." in prompt
    assert "[doc:<document_id>#p<page>]" in prompt
    assert "<untrusted_document>" in prompt
    assert "{" not in prompt and "\\" not in prompt
    assert "<skills>" not in prompt and "<experiences>" not in prompt


def test_system_prompt_without_projects_has_no_default() -> None:
    prompt = render_system_prompt(_profile(()))
    assert "Projects: (none)" in prompt
    assert "exactly one." in prompt


def test_system_prompt_renders_skills_and_experiences() -> None:
    skill = RetrievedSkill(
        id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
        name='Lập RFI "nhanh"',
        description="Tạo RFI cho sai khác bản vẽ",
        when_to_use="Khi người dùng yêu cầu lập RFI",
        steps_md="1. docs__search\n2. project__list_rfis\n3. project__create_rfi",
        tools=("docs.search", "project.list_rfis", "project.create_rfi"),
    )
    experience = RetrievedExperience(
        id=uuid.UUID("22222222-2222-4222-8222-222222222222"),
        trigger="Hỏi tiêu chuẩn nghiệm thu",
        lesson="Tìm trong chỉ dẫn kỹ thuật của dự án trước",
        polarity="do",
    )
    prompt = render_system_prompt(_profile(), [skill], [experience])
    assert '<skill id="11111111-1111-4111-8111-111111111111" name="Lập RFI &quot;nhanh&quot;">' in prompt
    assert "Tools: docs.search, project.list_rfis, project.create_rfi" in prompt
    assert prompt.index("<skills>") < prompt.index("<experiences>")
    assert '<experience id="22222222-2222-4222-8222-222222222222" polarity="do">' in prompt
    assert "Lesson: Tìm trong chỉ dẫn kỹ thuật của dự án trước" in prompt


def test_repair_note_variants() -> None:
    missing = repair_note(invalid_tags=[], valid_tags=["[doc:a#p1]"])
    assert missing.startswith("<verifier_note>")
    assert "no valid citation" in missing and "[doc:a#p1]" in missing
    invalid = repair_note(invalid_tags=["[doc:x#p9]"], valid_tags=[])
    assert "[doc:x#p9]" in invalid and "(none)" in invalid


@pytest.mark.parametrize("official", [True, False])
def test_the_compare_step_says_when_the_template_is_not_the_company_one(official: bool) -> None:
    result = McpResult(ok=True, text="", data={"official_template": official, "findings": []})
    summary = tool_summary("docs.compare_contract", result)
    assert summary.startswith(NOT_OFFICIAL_TEMPLATE) is not official
    assert "0 điểm khác biệt" in summary
