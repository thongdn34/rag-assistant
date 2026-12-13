"""Global daily model-token budget (SPEC §7): a per-day counter, a limit and 50/80/100 % alerts.

`DAILY_TOKEN_BUDGET=0` (the default) turns all of it off without touching the database.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.cost import BUDGET_TZ
from app.core.logging import get_logger
from app.core.settings import get_settings
from app.models import LlmUsage

log = get_logger(__name__)

ALERT_PERCENTS = (50, 80, 100)
DAILY_BUDGET_BLOCKED = "Bản demo đã dùng hết hạn mức mô hình hôm nay; vui lòng quay lại vào ngày mai."
_alert_tasks: set[asyncio.Task[None]] = set()


def _today() -> date:
    return datetime.now(UTC).astimezone(BUDGET_TZ).date()


def crossed_percents(before: int, after: int, budget: int) -> list[int]:
    """Alert thresholds passed when usage went from `before` to `after` tokens."""
    return [p for p in ALERT_PERCENTS if before * 100 < budget * p <= after * 100]


async def daily_budget_spent(session: AsyncSession) -> bool:
    budget = get_settings().daily_token_budget
    if budget <= 0:
        return False
    used = (
        await session.execute(select(LlmUsage.tokens).where(LlmUsage.day == _today()))
    ).scalar_one_or_none()
    return (used or 0) >= budget


async def record_usage(session: AsyncSession, tokens: int) -> None:
    """Add `tokens` to today's counter. The caller owns the transaction (commit)."""
    budget = get_settings().daily_token_budget
    if budget <= 0 or tokens <= 0:
        return
    day = _today()
    statement = insert(LlmUsage).values(day=day, tokens=tokens)
    upsert = statement.on_conflict_do_update(
        index_elements=[LlmUsage.day], set_={"tokens": LlmUsage.tokens + statement.excluded.tokens}
    )
    await session.execute(upsert)
    # The upsert holds the row lock until commit, so this reads our own total.
    total = (await session.execute(select(LlmUsage.tokens).where(LlmUsage.day == day))).scalar_one()
    for percent in crossed_percents(total - tokens, total, budget):
        log.warning("token_budget_alert", percent=percent, used=total, budget=budget, day=day.isoformat())
        _send_alert(f"MHC demo: {percent}% of the daily token budget used ({total}/{budget}, {day}).")


def usage_counter(new_session: Callable[[], AsyncSession]) -> Callable[[int], Awaitable[None]]:
    """Counts model tokens in a transaction of its own, so that a rollback by the caller (a failed or
    cancelled request) cannot undo what was already billed."""

    async def count(tokens: int) -> None:
        if get_settings().daily_token_budget <= 0 or tokens <= 0:
            return
        async with new_session() as session:
            await record_usage(session, tokens)
            await session.commit()

    return count


def _send_alert(text: str) -> None:
    url = get_settings().alert_webhook_url
    if url is None:
        return
    task = asyncio.create_task(_post(url.get_secret_value(), text))
    _alert_tasks.add(task)
    task.add_done_callback(_alert_tasks.discard)


async def _post(url: str, text: str) -> None:
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            (await client.post(url, json={"text": text})).raise_for_status()
    except httpx.HTTPError as exc:  # the URL is a secret: log the error type only
        log.error("token_budget_alert_failed", error=type(exc).__name__)
