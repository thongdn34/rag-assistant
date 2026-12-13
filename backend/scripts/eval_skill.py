"""Replay the critical web cases with one draft skill forced into the prompt and record the result (SPEC §12).

The runs use this process's own `AgentService` on the stack's database and MCP server. `retrieve_context`
returns only the candidate (the draft stays a draft, so no user can receive it), `learn=False` (no new
drafts, no counters) and every approval is rejected, so nothing is written to the business data. The
conversations are deleted afterwards; the run, step, event and audit rows stay, and the tokens count
against the budgets.

    python -m scripts.eval_skill <skill_id> --as <admin username> [--timeout 180]

`make eval-skill SKILL=<id>` runs it in the api container, which has the stack's model and database. The
cases are about the seeded demo data: run it on a seeded (demo or staging) stack. Exit code 0 passed,
1 failed, 2 nothing recorded. A mock-model result is a plumbing test and never counts for approval.
"""

import argparse
import asyncio
import dataclasses
import sys
import time
import uuid
from collections.abc import Sequence
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.checkpoint import open_checkpointer
from app.agent.events import EventBus
from app.agent.graph import AgentDeps, RetrieveContext
from app.agent.service import AgentService
from app.agent.tools import McpToolClient
from app.api.deps import load_user_context
from app.audit import record
from app.core.db import dispose_engine, get_sessionmaker
from app.core.settings import get_settings
from app.evals.cases import TERMINAL, Case, Observed, apply_event, evaluate, load_cases
from app.learning import RetrievedContext, RetrievedSkill
from app.learning.gate import content_sha256
from app.llm.chat import create_chat_model
from app.models import Conversation, Skill, SkillEval, User
from app.policy import UserContext, can_review_learning
from scripts.run_evals import DEFAULT_GOLDEN, DEFAULT_REGRESSION

DID_NOT_FINISH = "the run did not finish"


class SkillEvalError(Exception):
    """Nothing was recorded: the skill, the user or the stack cannot give a result."""


@dataclasses.dataclass(frozen=True)
class CaseOutcome:
    id: str
    passed: bool
    reasons: list[str]
    run_id: str | None


@dataclasses.dataclass(frozen=True)
class SkillEvalReport:
    passed: bool
    model: str
    cases: list[CaseOutcome]


def rejecting(case: Case) -> Case:
    """The case as a replay grades it: an approval it expects is rejected, so what the answer would have
    said after the write is not required."""
    if case.expect.approval != "approve":
        return case
    expect = case.expect.model_copy(update={"approval": "reject", "must_contain": []})
    return case.model_copy(update={"expect": expect})


async def _context_of(session: AsyncSession, username: str) -> UserContext | None:
    user_id = await session.scalar(select(User.id).where(User.username == username))
    return None if user_id is None else await load_user_context(session, user_id)


async def applicable_cases(
    session: AsyncSession, department_scope: str | None, cases: Sequence[Case]
) -> list[tuple[Case, UserContext]]:
    """The critical web cases whose user would be offered a skill of this department."""
    selected: list[tuple[Case, UserContext]] = []
    for case in cases:
        if case.channel != "web" or "critical" not in case.tags:
            continue
        ctx = await _context_of(session, case.username)
        if ctx is None:
            raise SkillEvalError(
                f"case {case.id}: no user {case.username} who may sign in (the replay needs the seeded demo "
                "accounts, so it cannot run on an SSO deployment)"
            )
        if department_scope is None or ctx.department_code == department_scope:
            selected.append((case, ctx))
    return selected


def forced(skill: RetrievedSkill) -> RetrieveContext:
    """Retrieval that offers the candidate for every question, and no experience."""

    async def retrieve(session: AsyncSession, ctx: UserContext, query: str) -> RetrievedContext:
        return RetrievedContext(skills=[skill])

    return retrieve


async def run_case(service: AgentService, ctx: UserContext, case: Case, limit_s: float) -> Observed:
    """One run of the case's question, rejecting every approval it asks for."""
    seen = Observed()
    started = time.perf_counter()
    run_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    try:
        async with asyncio.timeout(limit_s):
            run_id, conversation_id = await service.start_run(ctx, case.message)
            seen.run_id = str(run_id)
            await service.wait(run_id)
            answered: set[str] = set()
            while request := await _open_request(service, run_id, answered):
                approval_id = str(request["approval_id"])
                answered.add(approval_id)
                seen.approvals.append(
                    {"tool": request.get("tool"), "approve": False, "args": request.get("args")}
                )
                # No comment: the model would read it, and it must not learn that this is a test.
                await service.resume_run(
                    ctx, run_id, approval_id=approval_id, approve=False, channel="skill-eval"
                )
                await service.wait(run_id)
        for event in await service.events.events_after(run_id, 0, limit=1000):
            apply_event(event.type, event.data, seen)
            if event.type in TERMINAL:
                seen.outcome = event.type
    except TimeoutError:
        seen.error = f"timed out after {limit_s:g} s"
    except Exception as exc:  # one broken run must not stop the others
        seen.error = f"{type(exc).__name__}: {exc}"
    finally:
        if run_id is not None:
            await service.abandon(run_id)
        if conversation_id is not None:
            async with service.session_factory() as session:
                await session.execute(delete(Conversation).where(Conversation.id == conversation_id))
                await session.commit()
    seen.wall_ms = round((time.perf_counter() - started) * 1000)
    return seen


async def _open_request(
    service: AgentService, run_id: uuid.UUID, answered: set[str]
) -> dict[str, Any] | None:
    events = await service.events.events_after(run_id, 0, limit=1000)
    if events and events[-1].type == "approval.required" and events[-1].data["approval_id"] not in answered:
        return events[-1].data
    return None


def _stored_reason(reason: str) -> str:
    # The values asked about are the model's output; the tool name is enough in the database.
    return reason.split(":", 1)[0] if reason.startswith("approval for ") else reason


async def evaluate_skill(
    deps: AgentDeps,
    checkpointer: BaseCheckpointSaver[Any],
    skill_id: uuid.UUID,
    admin_username: str,
    cases: Sequence[Case],
    *,
    limit_s: float = 180.0,
) -> SkillEvalReport:
    """Replay, then record one `skill_evals` row and its audit row. Raises `SkillEvalError` (and records
    nothing) when there is no result: a run that did not finish is not a failure of the skill, unless
    another case did fail."""
    async with deps.session_factory() as session:
        admin = await _context_of(session, admin_username)
        if admin is None or not can_review_learning(admin):
            raise SkillEvalError(f"--as must name an admin, not {admin_username!r}")
        skill = await session.get(Skill, skill_id)
        if skill is None:
            raise SkillEvalError(f"no skill {skill_id}")
        if skill.status != "draft":
            raise SkillEvalError(f"skill {skill_id} is {skill.status}: only a draft is evaluated")
        candidate = RetrievedSkill(
            id=skill.id,
            name=skill.name,
            description=skill.description,
            when_to_use=skill.when_to_use,
            steps_md=skill.steps_md,
            tools=tuple(skill.tools or []),
        )
        name, sha = skill.name, content_sha256(skill)
        selected = await applicable_cases(session, skill.department_scope, cases)
    if not selected:
        raise SkillEvalError("no critical web case applies to this skill's department: it has not passed")

    service = AgentService(
        dataclasses.replace(deps, retrieve_context=forced(candidate), learn=False), checkpointer
    )
    outcomes: list[CaseOutcome] = []
    unfinished: list[str] = []
    try:
        for case, ctx in selected:
            seen = await run_case(service, ctx, case, limit_s)
            if seen.outcome == "run.completed":
                failures = [_stored_reason(f) for f in evaluate(rejecting(case), seen)]
            else:
                unfinished.append(f"{case.id} ({seen.error or 'no terminal event'})")
                failures = [DID_NOT_FINISH]
            outcomes.append(CaseOutcome(case.id, not failures, failures, seen.run_id))
        await service.wait_background()
    finally:
        await service.aclose()

    failed = [o for o in outcomes if o.reasons and o.reasons != [DID_NOT_FINISH]]
    if unfinished and not failed:
        raise SkillEvalError(f"nothing was recorded, runs did not finish: {'; '.join(unfinished)}")
    passed = not failed
    model = deps.chat.model_id
    async with deps.session_factory() as session:
        session.add(
            SkillEval(
                skill_id=skill_id,
                content_sha256=sha,
                model=model,
                passed=passed,
                cases=[dataclasses.asdict(o) for o in outcomes],
            )
        )
        await record(
            session,
            source="api",
            ctx=admin,
            event="admin_action",
            detail=f"skill.eval id={skill_id} name={name} model={model} "
            f"passed={'true' if passed else 'false'} cases={len(outcomes)}",
        )
        await session.commit()
    return SkillEvalReport(passed=passed, model=model, cases=outcomes)


def _print(report: SkillEvalReport) -> None:
    for outcome in report.cases:
        mark = "PASS" if outcome.passed else "FAIL"
        reasons = "" if outcome.passed else "\n       " + "; ".join(outcome.reasons)
        print(f"  {mark} {outcome.id:<42} run={outcome.run_id}{reasons}")
    verdict = "passed" if report.passed else "FAILED"
    print(f"skill eval {verdict} on model {report.model}; recorded")
    if report.model == "mock":
        print("note: the mock model is a plumbing test; this result does not count for approval")


async def main(args: argparse.Namespace) -> int:
    try:
        cases = load_cases(DEFAULT_GOLDEN, DEFAULT_REGRESSION)
    except FileNotFoundError as exc:
        print(f"no case files at {exc.filename} (`make eval-skill` mounts them)", file=sys.stderr)
        return 2
    settings = get_settings()
    sessions = get_sessionmaker()
    try:
        deps = AgentDeps(
            session_factory=sessions,
            chat=create_chat_model(settings),
            mcp=McpToolClient(settings.mcp_base_url),
            events=EventBus(sessions),
            learn=False,
        )
        # Not `recover_orphans()`: that would fail the runs the api is working on.
        async with open_checkpointer(settings.checkpointer_url) as checkpointer:
            report = await evaluate_skill(
                deps, checkpointer, args.skill_id, args.admin, cases, limit_s=args.timeout
            )
    except SkillEvalError as exc:
        print(f"skill eval: {exc}", file=sys.stderr)
        return 2
    finally:
        await dispose_engine()
    _print(report)
    return 0 if report.passed else 1


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Replay the critical cases with a draft skill.")
    parser.add_argument("skill_id", type=uuid.UUID)
    parser.add_argument("--as", dest="admin", required=True, help="username of the admin running this")
    parser.add_argument("--timeout", type=float, default=180.0, help="seconds per case")
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
