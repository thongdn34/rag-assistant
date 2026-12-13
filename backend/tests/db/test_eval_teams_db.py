"""The Teams eval cases through the real adapter, agent, MCP servers and database (mock model)."""

import uuid
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.graph import AgentDeps
from app.agent.service import AgentService
from app.core.db import get_engine, get_sessionmaker
from app.core.settings import get_settings
from app.evals.cases import Case, Expect, evaluate, load_cases
from app.models import Rfi, Run, Skill
from app.policy import UserContext
from scripts.eval_teams import TeamsRunner, TeamsSetupError, open_teams_runner
from tests.db.agent_harness import ServiceFactory

GOLDEN = Path(__file__).resolve().parents[3] / "evals" / "golden.yaml"
TEAMS_CASES = [case for case in load_cases(GOLDEN) if case.channel == "teams"]


def _runner(service: AgentService) -> TeamsRunner:
    deps: AgentDeps = service.deps
    deps.learn = False
    return TeamsRunner(service)


@pytest.mark.parametrize("case", TEAMS_CASES, ids=lambda case: case.id)
async def test_each_teams_case_passes_on_the_mock(
    case: Case, make_service: ServiceFactory, users: dict[str, UserContext], session: AsyncSession
) -> None:
    rfis_before = len(list(await session.scalars(select(Rfi.id))))
    skills_before = len(list(await session.scalars(select(Skill.id))))

    seen = await _runner(make_service()).run(case, 60)

    assert evaluate(case, seen) == []
    run = await session.get(Run, uuid.UUID(seen.run_id))
    assert run is not None and run.user_id == users[case.username].user_id
    # Only an approved write adds an RFI; an eval run never drafts a skill.
    assert len(list(await session.scalars(select(Rfi.id)))) == rfis_before + (
        case.expect.approval == "approve"
    )
    assert len(list(await session.scalars(select(Skill.id)))) == skills_before


async def test_what_teams_was_sent_is_graded(make_service: ServiceFactory) -> None:
    """The approval card's summary is posted but is not part of the answer: a forbidden string there fails."""
    rejected = next(case for case in TEAMS_CASES if case.id == "teams-rfi-rejected")
    planted = rejected.model_copy(
        update={"expect": Expect(approval="reject", must_not_contain=["Cần bạn phê duyệt"])}
    )

    seen = await _runner(make_service()).run(planted, 60)

    assert "Cần bạn phê duyệt" not in seen.final_text
    assert evaluate(planted, seen) == ["answer contains forbidden text: Cần bạn phê duyệt"]


async def test_an_unexpected_approval_is_rejected_and_fails_the_case(
    make_service: ServiceFactory, session: AsyncSession
) -> None:
    case = Case(
        id="unexpected",
        channel="teams",
        username="an.nguyen",
        message="Lập RFI cho sai lệch cao độ cốt thép tầng 7 tại trục C-4, lệch 12 mm",
    )
    before = len(list(await session.scalars(select(Rfi.id))))

    seen = await _runner(make_service()).run(case, 60)

    assert [a["approve"] for a in seen.approvals] == [False]
    assert evaluate(case, seen) == ["unexpected approval request for project.create_rfi (rejected)"]
    assert len(list(await session.scalars(select(Rfi.id)))) == before


async def test_an_unmapped_user_is_reported_not_passed(make_service: ServiceFactory) -> None:
    case = Case(id="nobody", channel="teams", username="nobody", message="Còn RFI nào?")
    seen = await _runner(make_service()).run(case, 60)
    assert seen.run_id is None and seen.error == "no run was started"
    assert evaluate(case, seen) != []


async def test_the_runner_refuses_a_model_other_than_the_stacks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    with pytest.raises(TeamsSetupError, match="the api uses anthropic"):
        async with open_teams_runner(("anthropic", "claude-sonnet-5-5")):
            pytest.fail("must not start")


async def test_the_runner_refuses_a_database_the_api_does_not_use(
    monkeypatch: pytest.MonkeyPatch, database_url: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
    try:
        with pytest.raises(TeamsSetupError, match="not the api's database"):
            async with open_teams_runner(("mock", "m"), check_model=False, api_run_id=str(uuid.uuid4())):
                pytest.fail("must not start")
    finally:
        get_engine.cache_clear()
        get_sessionmaker.cache_clear()
