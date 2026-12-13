import json
import uuid
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import load_user_context
from app.audit import budget_status, department_tokens_used, is_over_budget, record, result_hash
from app.models import AuditLog, Department, Run, User
from app.policy import REDACTED, UserContext


async def _ctx(session: AsyncSession, username: str) -> UserContext:
    user_id = (await session.execute(select(User.id).where(User.username == username))).scalar_one()
    ctx = await load_user_context(session, user_id)
    assert ctx is not None
    return ctx


async def test_audit_row_is_redacted(session: AsyncSession, seeded: None) -> None:
    ctx = await _ctx(session, "lan.tran")
    run_id = uuid.uuid4()
    args = {"employee_code": "NV001", "note": "liên hệ 0901 234 501"}
    result = {"full_name": "Nguyễn Văn An", "base_salary_vnd": 22_000_000, "allowance_vnd": 3_000_000,
              "phone": "0901 234 501"}  # fmt: skip
    row = await record(
        session,
        source="mcp",
        ctx=ctx,
        event="tool_call",
        tool="hr.get_salary",
        args={**args, "salary": {"base_salary_vnd": 1}},
        result=result,
        run_id=run_id,
        detail="gọi 0901234501",
    )
    await session.commit()

    stored = (await session.execute(select(AuditLog).where(AuditLog.id == row.id))).scalar_one()
    assert stored.source == "mcp"
    assert stored.role == "hr"
    assert stored.user_id == ctx.user_id
    assert stored.run_id == run_id
    assert stored.args_redacted == {
        "employee_code": "NV001",
        "note": f"liên hệ {REDACTED}",
        "salary": REDACTED,
    }
    assert stored.result_hash == result_hash(result)
    assert stored.detail == f"gọi {REDACTED}"
    dumped = json.dumps([stored.args_redacted, stored.detail, stored.result_hash], ensure_ascii=False)
    for secret in ("22000000", "3000000", "0901", "234 501"):
        assert secret not in dumped


async def test_audit_without_user(session: AsyncSession) -> None:
    row = await record(session, source="api", ctx=None, event="tool_denied", tool="hr.get_salary")
    await session.commit()
    assert row.user_id is None and row.args_redacted is None and row.result_hash is None


async def test_department_budget(session: AsyncSession, seeded: None) -> None:
    ctx = await _ctx(session, "lan.tran")
    month = date(2031, 5, 1)  # a month no other test writes runs in
    assert await department_tokens_used(session, "hr", month) == 0
    session.add_all(
        [
            Run(user_id=ctx.user_id, status="completed", tokens_in=400_000, tokens_out=100_000,
                created_at=datetime(2031, 5, 10, tzinfo=UTC)),
            Run(user_id=ctx.user_id, status="completed", tokens_in=300_000, tokens_out=200_000,
                created_at=datetime(2031, 5, 31, 18, 0, tzinfo=UTC)),  # 2031-06-01 01:00 in Vietnam
            Run(user_id=ctx.user_id, status="completed", tokens_in=9, tokens_out=9,
                created_at=datetime(2031, 4, 30, 17, 30, tzinfo=UTC)),  # 2031-05-01 00:30 in Vietnam
        ]
    )  # fmt: skip
    await session.commit()

    assert await department_tokens_used(session, "hr", month) == 500_018
    assert await department_tokens_used(session, "construction", month) == 0
    status = await budget_status(session, "hr", month)
    assert (status.used, status.budget, status.over) == (500_018, 1_000_000, False)
    assert not await is_over_budget(session, "hr", month)

    hr = (await session.execute(select(Department).where(Department.code == "hr"))).scalar_one()
    hr.monthly_token_budget = 500_000
    await session.commit()
    assert await is_over_budget(session, "hr", month)
    assert await is_over_budget(session, "no-such-department", month)


async def test_a_nul_byte_cannot_hide_a_phone_number_from_redaction(
    session: AsyncSession, seeded: None
) -> None:
    ctx = await _ctx(session, "an.nguyen")
    row = await record(
        session,
        source="api",
        ctx=ctx,
        event="access_denied",
        args={"note": "gọi 0912\x00345678", "list": ["0912\x00 345 678"]},
        detail="upload project_code=X 0912\x00345678",
    )
    await session.commit()
    stored = (await session.execute(select(AuditLog).where(AuditLog.id == row.id))).scalar_one()
    assert stored.detail == f"upload project_code=X {REDACTED}"
    assert stored.args_redacted == {"note": f"gọi {REDACTED}", "list": [REDACTED]}
