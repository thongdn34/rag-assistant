"""LLM cost from token usage and a per-model price table; monthly department token budgets."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import Department, Run, User

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ModelPrice:
    input_per_mtok: float
    output_per_mtok: float


# Anthropic first-party list prices, USD per million tokens (checked 2026-12-11).
# Claude Haiku 5.5 is $0.50 / $2.50 for prompts above 100K tokens; runs aggregate several calls, so the
# base tier is used (demo prompts stay far below 100K).
PRICES: dict[str, ModelPrice] = {
    "claude-sonnet-5-5": ModelPrice(input_per_mtok=2.00, output_per_mtok=10.00),
    "claude-haiku-5-5": ModelPrice(input_per_mtok=0.10, output_per_mtok=0.50),
}
FREE_MODELS = frozenset({"mock"})

# Budgets are calendar months in Vietnam time (UTC+7, no DST).
BUDGET_TZ = timezone(timedelta(hours=7))


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float:
    """USD cost of `tokens_in`/`tokens_out` on `model`. Unknown models cost 0 and log a warning."""
    if model in FREE_MODELS:
        return 0.0
    price = PRICES.get(model)
    if price is None:
        log.warning("unknown_model_price", model=model)
        return 0.0
    total = tokens_in * price.input_per_mtok + tokens_out * price.output_per_mtok
    return round(total / 1_000_000, 6)


def month_bounds(month: date) -> tuple[datetime, datetime]:
    """[start, end) of the calendar month containing `month`, in BUDGET_TZ, as aware datetimes."""
    start = datetime(month.year, month.month, 1, tzinfo=BUDGET_TZ)
    next_year, next_month = (month.year + 1, 1) if month.month == 12 else (month.year, month.month + 1)
    return start, datetime(next_year, next_month, 1, tzinfo=BUDGET_TZ)


def current_month() -> date:
    return datetime.now(UTC).astimezone(BUDGET_TZ).date().replace(day=1)


async def department_tokens_used(session: AsyncSession, department_code: str, month: date) -> int:
    """Sum of tokens_in + tokens_out of runs by users of `department_code` in `month`."""
    start, end = month_bounds(month)
    stmt = (
        select(func.coalesce(func.sum(Run.tokens_in + Run.tokens_out), 0))
        .select_from(Run)
        .join(User, User.id == Run.user_id)
        .join(Department, Department.id == User.department_id)
        .where(Department.code == department_code, Run.created_at >= start, Run.created_at < end)
    )
    return int((await session.execute(stmt)).scalar_one())


@dataclass(frozen=True, slots=True)
class BudgetStatus:
    department_code: str
    month: date
    used: int
    budget: int

    @property
    def over(self) -> bool:
        return self.used >= self.budget


async def budget_status(
    session: AsyncSession, department_code: str, month: date | None = None
) -> BudgetStatus:
    month = (month or current_month()).replace(day=1)
    budget = (
        await session.execute(
            select(Department.monthly_token_budget).where(Department.code == department_code)
        )
    ).scalar_one_or_none()
    used = await department_tokens_used(session, department_code, month)
    # Unknown department → budget 0 → blocked (fail closed).
    return BudgetStatus(department_code=department_code, month=month, used=used, budget=budget or 0)


async def is_over_budget(session: AsyncSession, department_code: str, month: date | None = None) -> bool:
    return (await budget_status(session, department_code, month)).over
