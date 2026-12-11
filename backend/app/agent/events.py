"""Run event bus: every SSE event is persisted to `run_events` (seq 1, 2, … per run) and wakes live
listeners in this process. Reconnecting clients replay the events after their `Last-Event-ID`.

Event types and payloads: SPEC §7. The api process is the only writer of a run's events; a per-run
lock keeps `seq` gap-free and ordered.
"""

import asyncio
import contextlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import RunEvent

TERMINAL_EVENTS = frozenset({"run.completed", "run.failed"})


@dataclass(frozen=True, slots=True)
class StoredEvent:
    seq: int
    type: str
    data: dict[str, Any]
    created_at: datetime


def _jsonable(data: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(data, ensure_ascii=False, default=str))


class EventBus:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._locks: dict[uuid.UUID, asyncio.Lock] = {}
        self._latest: dict[uuid.UUID, int] = {}
        self._signals: dict[uuid.UUID, asyncio.Event] = {}

    async def emit(self, run_id: uuid.UUID, type_: str, data: dict[str, Any]) -> int:
        """Persist the event and wake listeners; returns its `seq`."""
        payload = _jsonable(data)
        lock = self._locks.setdefault(run_id, asyncio.Lock())
        async with lock, self._session_factory() as session:
            last = await session.scalar(
                select(func.coalesce(func.max(RunEvent.seq), 0)).where(RunEvent.run_id == run_id)
            )
            seq = int(last or 0) + 1
            session.add(RunEvent(run_id=run_id, seq=seq, type=type_, data=payload))
            await session.commit()
        self._latest[run_id] = max(seq, self._latest.get(run_id, 0))
        signal = self._signals.pop(run_id, None)
        if signal is not None:
            signal.set()
        if type_ in TERMINAL_EVENTS:
            self._locks.pop(run_id, None)
        return seq

    async def events_after(self, run_id: uuid.UUID, after_seq: int, limit: int = 500) -> list[StoredEvent]:
        async with self._session_factory() as session:
            rows = await session.execute(
                select(RunEvent)
                .where(RunEvent.run_id == run_id, RunEvent.seq > after_seq)
                .order_by(RunEvent.seq)
                .limit(limit)
            )
            return [
                StoredEvent(seq=row.seq, type=row.type, data=row.data, created_at=row.created_at)
                for row in rows.scalars()
            ]

    async def wait(self, run_id: uuid.UUID, after_seq: int, max_wait: float) -> None:
        """Return when an event newer than `after_seq` was emitted in this process, or after `max_wait` s."""
        if self._latest.get(run_id, 0) > after_seq:
            return
        signal = self._signals.setdefault(run_id, asyncio.Event())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(signal.wait(), max_wait)
