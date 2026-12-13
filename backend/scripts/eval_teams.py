"""Eval cases with `channel: teams` (used by `scripts/run_evals.py`).

The real `TeamsAdapter` runs in this process against the running stack's Postgres and MCP server, with a
locally signed Bot Framework token and a fake connector: nothing is sent to Microsoft, and the api gets no
test key or extra endpoint. So the agent code under test is this checkout's, not the api container's; the
model must be the same as the container's. Host and CI only: the helpers live in `tests/`, which the image
does not ship.

Forbidden text is looked for in everything the bot posted (texts and cards), because that is what reaches
Teams.
"""

import asyncio
import json
import time
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, cast

from sqlalchemy import select

from app.agent.checkpoint import open_checkpointer
from app.agent.events import EventBus
from app.agent.graph import AgentDeps
from app.agent.service import AgentService
from app.agent.tools import McpToolClient
from app.core.db import dispose_engine, get_sessionmaker
from app.core.settings import get_settings
from app.evals.cases import TERMINAL, Case, Observed, apply_event, approves
from app.llm.chat import create_chat_model
from app.models import Run, User
from app.teams import cards
from app.teams.service import TeamsAdapter, teams_conversation_id

SENDER_ID = "eeeeeeee-0000-4000-8000-000000000001"
"""The Entra object id the signed activities carry; mapped to the case's user."""


class TeamsSetupError(Exception):
    """The runner cannot grade the running stack (no Teams case was run)."""


class TeamsRunner:
    """Runs one Teams case at a time through the adapter."""

    def __init__(self, service: AgentService) -> None:
        self._service = service

    async def run(self, case: Case, limit_s: float) -> Observed:
        seen = Observed()
        started = time.perf_counter()
        try:
            async with asyncio.timeout(limit_s):
                await self._converse(case, seen)
        except TimeoutError:
            seen.error = f"timed out after {limit_s:g} s"
        except Exception as exc:  # one broken case must not stop the others
            seen.error = f"{type(exc).__name__}: {exc}"
        seen.wall_ms = round((time.perf_counter() - started) * 1000)
        return seen

    async def _converse(self, case: Case, seen: Observed) -> None:
        from tests.teams_helpers import (
            TENANT_ID,
            FakeConnector,
            activity,
            bearer,
            card_action,
            card_text,
            verifier,
        )

        connector = FakeConnector()
        adapter = TeamsAdapter(
            verifier=verifier(),
            connector=connector,
            agent=self._service,
            tenant_id=TENANT_ID,
            user_map={SENDER_ID: case.username},
        )
        conversation = f"a:eval-{case.id}-{uuid.uuid4().hex}"
        replies: list[str] = []  # cards returned as invoke results (they replace the clicked card)

        async def post(body: dict[str, Any]) -> None:
            async def read_body() -> bytes:
                return json.dumps(body).encode("utf-8")

            reply = await adapter.handle(bearer()["Authorization"], read_body)
            if reply.status != 200:
                raise RuntimeError(f"the adapter answered {reply.status}")
            value = (reply.body or {}).get("value")
            if isinstance(value, dict):
                replies.append(card_text(cast(dict[str, Any], value)))
            elif value:
                replies.append(str(value))
            await self._service.wait_background()

        await post(activity(SENDER_ID, conversation, text=case.message))
        run_id = await self._run_of(case.username, conversation)
        if run_id is None:
            seen.error = "no run was started"
        else:
            seen.run_id = str(run_id)
            await self._service.wait(run_id)
            answered: set[str] = set()
            while (request := self._open_request(connector.cards(conversation), answered)) is not None:
                approval_id = request["approval_id"]
                answered.add(approval_id)
                asked = next(
                    event.data
                    for event in await self._service.events.events_after(run_id, 0, limit=1000)
                    if event.type == "approval.required" and event.data.get("approval_id") == approval_id
                )
                # Unexpected approvals are rejected so nothing is written; the check fails.
                approve = approves(case, seen)
                seen.approvals.append(
                    {"tool": asked.get("tool"), "approve": approve, "args": asked.get("args")}
                )
                verb = cards.APPROVE_VERB if approve else cards.REJECT_VERB
                data = {**request, "comment": f"eval {case.id}"}
                await post(card_action(SENDER_ID, conversation, verb, data))
                await self._service.wait(run_id)
            for event in await self._service.events.events_after(run_id, 0, limit=1000):
                apply_event(event.type, event.data, seen)
                if event.type in TERMINAL:
                    seen.outcome = event.type

        texts = connector.texts(conversation)
        # What the user reads as the answer (with the "Nguồn:" list), and everything that was posted.
        seen.final_text = "\n\n".join(texts)
        posted = [*texts, *(card_text(card) for card in connector.cards(conversation)), *replies]
        seen.sent_text = "\n\n".join(posted)

    @staticmethod
    def _open_request(sent: list[dict[str, Any]], answered: set[str]) -> dict[str, str] | None:
        """The `{run_id, approval_id}` of the first approval card not yet decided."""
        for card in sent:
            for action in cast(list[dict[str, Any]], card.get("actions") or []):
                data = cast(dict[str, str], action.get("data") or {})
                if "approval_id" in data and data["approval_id"] not in answered:
                    return data
        return None

    async def _run_of(self, username: str, chat_conversation: str) -> uuid.UUID | None:
        async with self._service.session_factory() as session:
            user_id = await session.scalar(select(User.id).where(User.username == username))
            if user_id is None:
                return None
            conversation_id = teams_conversation_id(user_id, chat_conversation)
            return await session.scalar(select(Run.id).where(Run.conversation_id == conversation_id))


def _label(provider: str, model: str) -> tuple[str, str]:
    return provider, "MockChatModel (scripted)" if provider == "mock" else model


@asynccontextmanager
async def open_teams_runner(
    stack: tuple[str, str], *, check_model: bool = True, api_run_id: str | None = None
) -> AsyncGenerator[TeamsRunner]:
    """A runner on the stack's database and MCP server (settings from the environment, as the api reads
    them). `stack` is the `(provider, model)` of the api container; `api_run_id` a run the api just made,
    which this process must find in its own database. Skills and counters are not touched (`learn=False`)."""
    try:
        import tests.teams_helpers  # noqa: F401
    except ImportError as exc:
        raise TeamsSetupError("they need the repository checkout (backend/tests/teams_helpers.py)") from exc
    try:
        settings = get_settings()
    except ValueError as exc:  # pydantic's ValidationError: names variables, never values
        raise TeamsSetupError(f"this process cannot read its own settings: {exc}") from exc
    local = _label(settings.llm_provider, settings.llm_model)
    if check_model and local != stack:
        raise TeamsSetupError(
            f"this process would use {local[0]}/{local[1]} but the api uses {stack[0]}/{stack[1]}; set "
            "LLM_PROVIDER and LLM_MODEL to the api's values (`make eval` reads .env)"
        )
    sessions = get_sessionmaker()
    if api_run_id is not None:
        async with sessions() as session:
            found = await session.get(Run, uuid.UUID(api_run_id))
        if found is None:
            await dispose_engine()
            raise TeamsSetupError(
                "DATABASE_URL is not the api's database: a run the api just made is not in it"
            )
    deps = AgentDeps(
        session_factory=sessions,
        chat=create_chat_model(settings),
        mcp=McpToolClient(settings.mcp_base_url),
        events=EventBus(sessions),
        learn=False,
    )
    try:
        async with open_checkpointer(settings.checkpointer_url) as checkpointer:
            # Not `recover_orphans()`: that would fail the runs the api is working on.
            service = AgentService(deps, checkpointer)
            try:
                yield TeamsRunner(service)
                await service.wait_background()
            finally:
                await service.aclose()
    finally:
        await dispose_engine()
