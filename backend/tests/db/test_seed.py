from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Department, Employee, LeaveBalance, Rfi, Salary, User
from scripts.seed import seed_all

EXPECTED_COUNTS = {
    "departments": 3,
    "employees": 20,
    "users": 3,
    "leave_balances": 20,
    "salaries": 20,
    "projects": 2,
    "progress_items": 18,
    "rfis": 6,
}


async def test_seed_is_idempotent(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with sessionmaker() as s:
        first = await seed_all(s, documents=False)
    async with sessionmaker() as s:
        second = await seed_all(s, documents=False)
    assert first.counts == second.counts == EXPECTED_COUNTS


async def test_seed_content(session: AsyncSession, seeded: None) -> None:
    users = {u.username: u for u in (await session.execute(select(User))).scalars()}
    assert set(users) == {"an.nguyen", "lan.tran", "minh.le"}
    an = users["an.nguyen"]
    assert (an.role, an.project_codes) == ("engineer", ["MHC-A"])
    assert an.acl_groups == ["all-staff", "project-MHC-A"]
    assert users["lan.tran"].acl_groups == ["all-staff", "hr-confidential"]
    assert users["lan.tran"].project_codes == []
    minh = users["minh.le"]
    assert set(minh.acl_groups) == {"all-staff", "project-MHC-A", "project-MHC-B", "hr-confidential"}
    assert minh.project_codes == ["MHC-A", "MHC-B"]
    assert all(u.employee_id is not None for u in users.values())

    balance = (
        await session.execute(
            select(LeaveBalance).where(LeaveBalance.employee_id == an.employee_id, LeaveBalance.year == 2026)
        )
    ).scalar_one()
    assert (balance.total, balance.used) == (12, 4)

    budgets = dict((await session.execute(select(Department.code, Department.monthly_token_budget))).all())
    assert budgets == {"construction": 2_000_000, "hr": 1_000_000, "it": 1_000_000}

    emails = (await session.execute(select(Employee.email))).scalars().all()
    assert all(email.endswith("@mhc.example") for email in emails)
    assert (await session.execute(select(func.count()).select_from(Salary))).scalar_one() == 20

    rfis = (await session.execute(select(Rfi))).scalars().all()
    by_status = Counter((r.project_code, r.status) for r in rfis)
    assert by_status == {
        ("MHC-A", "open"): 3,
        ("MHC-A", "closed"): 1,
        ("MHC-B", "open"): 1,
        ("MHC-B", "closed"): 1,
    }
    assert not any("tầng 5" in r.title.lower() or "cao độ" in r.title.lower() for r in rfis)
