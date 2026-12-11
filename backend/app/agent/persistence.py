"""`run_steps` rows of a run: `ord` is allocated per run (1, 2, …) and doubles as the SSE `step` id."""

import uuid
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import RunStep
from app.policy import redact, redact_text

SUMMARY_CHARS = 500


def _summary(text: str | None) -> str | None:
    if text is None:
        return None
    flat = " ".join(redact_text(text).split())
    return flat if len(flat) <= SUMMARY_CHARS else flat[: SUMMARY_CHARS - 1] + "…"


def _args(tool: str | None, args: dict[str, Any] | None) -> dict[str, Any] | None:
    if args is None:
        return None
    redacted = redact(tool, args)
    return redacted if isinstance(redacted, dict) else {"value": redacted}


class StepRecorder:
    """Writes `run_steps` rows. One writer per run at a time (the run's task), so `max(ord) + 1` is safe."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def start(
        self,
        run_id: uuid.UUID,
        kind: str,
        *,
        tool: str | None = None,
        args: dict[str, Any] | None = None,
    ) -> int:
        """Insert a step (outcome pending) and return its `ord`."""
        async with self._session_factory() as session:
            last = await session.scalar(
                select(func.coalesce(func.max(RunStep.ord), 0)).where(RunStep.run_id == run_id)
            )
            ord_ = int(last or 0) + 1
            session.add(RunStep(run_id=run_id, ord=ord_, kind=kind, tool=tool, args=_args(tool, args)))
            await session.commit()
        return ord_

    async def finish(
        self,
        run_id: uuid.UUID,
        ord_: int,
        *,
        ok: bool,
        summary: str | None = None,
        tokens_in: int = 0,
        tokens_out: int = 0,
        ms: int | None = None,
    ) -> None:
        async with self._session_factory() as session:
            await session.execute(
                update(RunStep)
                .where(RunStep.run_id == run_id, RunStep.ord == ord_)
                .values(
                    ok=ok,
                    result_summary=_summary(summary),
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    ms=ms,
                )
            )
            await session.commit()

    async def pending_approval(self, session: AsyncSession, run_id: uuid.UUID) -> RunStep | None:
        """The approval step still waiting for the user's decision, if any."""
        found = await session.execute(
            select(RunStep)
            .where(RunStep.run_id == run_id, RunStep.kind == "approval", RunStep.ok.is_(None))
            .order_by(RunStep.ord.desc())
            .limit(1)
        )
        return found.scalar_one_or_none()
