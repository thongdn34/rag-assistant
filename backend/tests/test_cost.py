from datetime import date, datetime, timedelta, timezone

import pytest
from structlog.testing import capture_logs

from app.audit import PRICES, canonical_json, cost_usd, result_hash
from app.audit.cost import BudgetStatus, month_bounds

VN = timezone(timedelta(hours=7))


def test_price_table_has_configured_models() -> None:
    assert PRICES["claude-sonnet-5-5"].input_per_mtok == 2.00
    assert PRICES["claude-sonnet-5-5"].output_per_mtok == 10.00
    assert PRICES["claude-haiku-5-5"].input_per_mtok == 0.10
    assert PRICES["claude-haiku-5-5"].output_per_mtok == 0.50


@pytest.mark.parametrize(
    ("model", "tokens_in", "tokens_out", "expected"),
    [
        ("claude-sonnet-5-5", 1_000_000, 0, 2.0),
        ("claude-sonnet-5-5", 0, 1_000_000, 10.0),
        ("claude-sonnet-5-5", 12_345, 678, 0.03147),
        ("claude-haiku-5-5", 1_000_000, 1_000_000, 0.6),
        ("claude-haiku-5-5", 1_000, 200, 0.0002),
        ("claude-sonnet-5-5", 0, 0, 0.0),
        ("mock", 10_000_000, 10_000_000, 0.0),
    ],
)
def test_cost_usd(model: str, tokens_in: int, tokens_out: int, expected: float) -> None:
    assert cost_usd(model, tokens_in, tokens_out) == pytest.approx(expected)


def test_unknown_model_costs_zero_and_warns() -> None:
    with capture_logs() as logs:
        assert cost_usd("gpt-imaginary", 1_000, 1_000) == 0.0
    assert any(
        entry["event"] == "unknown_model_price" and entry["model"] == "gpt-imaginary" for entry in logs
    )


def test_mock_does_not_warn() -> None:
    with capture_logs() as logs:
        cost_usd("mock", 5, 5)
    assert logs == []


@pytest.mark.parametrize(
    ("month", "start", "end"),
    [
        (date(2026, 12, 11), datetime(2026, 12, 1, tzinfo=VN), datetime(2027, 1, 1, tzinfo=VN)),
        (date(2026, 2, 28), datetime(2026, 2, 1, tzinfo=VN), datetime(2026, 3, 1, tzinfo=VN)),
    ],
)
def test_month_bounds(month: date, start: datetime, end: datetime) -> None:
    assert month_bounds(month) == (start, end)


def test_budget_status_over() -> None:
    assert BudgetStatus("hr", date(2026, 12, 1), used=1_000_000, budget=1_000_000).over
    assert not BudgetStatus("hr", date(2026, 12, 1), used=999_999, budget=1_000_000).over
    assert BudgetStatus("x", date(2026, 12, 1), used=0, budget=0).over


def test_result_hash_is_canonical() -> None:
    assert result_hash(None) is None
    a = result_hash({"b": 1, "a": [1, "Bê tông"]})
    b = result_hash({"a": [1, "Bê tông"], "b": 1})
    assert a == b
    assert a is not None and len(a) == 64
    assert canonical_json({"b": 1, "a": "đ"}) == '{"a":"đ","b":1}'
    assert result_hash({"a": 1}) != result_hash({"a": 2})
