"""`hr` MCP server: `directory`, `my_leave_balance`, `submit_leave_request` (approval), `get_salary`.

Salary values only ever leave through `get_salary` (hr/admin); audit rows store the result hash only.
Phone numbers are returned only to hr/admin callers.
"""

import re
import uuid
from datetime import date, timedelta
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult
from pydantic import Field
from sqlalchemy import ColumnElement, Select, and_, func, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import InvalidInput, NotFound
from app.mcp_servers.common import (
    WRITE_NOTE,
    McpContext,
    ToolCall,
    ToolOutput,
    ToolRunner,
    json_output,
    new_server,
)
from app.models import Department, Employee, LeaveBalance, LeaveRequest, Salary
from app.policy import UserContext

LEAVE_YEAR = 2026
DIRECTORY_LIMIT = 20
SALARY_LIMIT = 5
MAX_LEAVE_SPAN_DAYS = 31
PHONE_ROLES = frozenset({"hr", "admin"})

DIRECTORY_DESCRIPTION = """\
Look up colleagues in the company directory (danh bạ nhân viên) by name, job title (chức danh), \
department (phòng ban), email or employee code. Matching ignores Vietnamese diacritics and case; every \
word of the query must match the start of a word (e.g. 'Hùng', 'ky su ket cau').

Returns employees[{code, full_name, title, department, email, phone?}] (at most 20). Phone numbers are only \
included for HR and admin users; salaries are never included (use hr.get_salary, HR only)."""

LEAVE_BALANCE_DESCRIPTION = f"""\
The current user's own annual leave balance (số ngày phép năm còn lại) for {LEAVE_YEAR}.

Returns {{employee_code, full_name, year, total, used, pending, remaining}} in days, where pending is the \
working days of leave requests still awaiting approval (đơn chờ duyệt) and remaining = total - used - \
pending. Use it before proposing a leave request."""

SUBMIT_LEAVE_DESCRIPTION = f"""\
Submit a leave request (đơn xin nghỉ phép) for the current user, from from_date to to_date inclusive. \
The request is created with status 'pending' for the manager to approve.

Checks: dates in the same year with a leave balance ({LEAVE_YEAR}), from_date <= to_date, span at most \
{MAX_LEAVE_SPAN_DAYS} days, at least one working day (Mon-Fri), and working days <= remaining balance. \
Returns {{id, from_date, to_date, working_days, reason, status, remaining_after}}.

{WRITE_NOTE}"""

SALARY_DESCRIPTION = """\
Salary information (thông tin lương: lương cơ bản, phụ cấp) of employees matching a name, code or email. \
HR and admin only; any other role is denied and the attempt is audited. Never reveal salaries to users \
who did not get them from this tool.

Returns employees[{code, full_name, title, department, base_salary_vnd, allowance_vnd, updated_at}] (at \
most 5 matches)."""


def _employee_match(query: str) -> ColumnElement[bool]:
    """Every query word must start a word of code/name/title/department/email (diacritic-insensitive)."""
    haystack = func.immutable_unaccent(
        func.lower(
            func.concat_ws(
                " ", Employee.code, Employee.full_name, Employee.title, Department.name, Employee.email
            )
        )
    )
    conditions = [
        haystack.regexp_match(
            func.concat("(^|[^[:alnum:]])", func.immutable_unaccent(func.lower(re.escape(token))))
        )
        for token in query.split()
    ]
    return and_(*conditions) if conditions else true()


def _employees_query(query: str) -> Select[Employee, str]:
    return (
        select(Employee, Department.name)
        .join(Department, Department.id == Employee.department_id)
        .where(_employee_match(query))
        .order_by(Employee.code)
    )


def working_days(start: date, end: date) -> int:
    """Monday–Friday days between `start` and `end`, inclusive."""
    days = (end - start).days + 1
    return sum(1 for offset in range(max(days, 0)) if (start + timedelta(days=offset)).weekday() < 5)


async def _pending_days(session: AsyncSession, employee_id: uuid.UUID, year: int) -> int:
    rows = await session.execute(
        select(LeaveRequest.from_date, LeaveRequest.to_date).where(
            LeaveRequest.employee_id == employee_id,
            LeaveRequest.status == "pending",
            func.extract("year", LeaveRequest.from_date) == year,
        )
    )
    return sum(working_days(start, end) for start, end in rows.tuples())


async def _balance(
    session: AsyncSession, ctx: UserContext, year: int, *, lock: bool = False
) -> dict[str, Any]:
    if ctx.employee_id is None:
        raise NotFound("Tài khoản của bạn chưa được liên kết với hồ sơ nhân viên.")
    employee = await session.get(Employee, ctx.employee_id)
    balance = await session.get(LeaveBalance, (ctx.employee_id, year), with_for_update=lock)
    if employee is None or balance is None:
        raise NotFound(f"Không có dữ liệu ngày phép năm {year} của bạn.")
    pending = await _pending_days(session, ctx.employee_id, year)
    return {
        "employee_code": employee.code,
        "full_name": employee.full_name,
        "year": year,
        "total": balance.total,
        "used": balance.used,
        "pending": pending,
        "remaining": balance.total - balance.used - pending,
    }


def build_hr_server(runner: ToolRunner) -> FastMCP:
    server = new_server(
        "hr",
        "HR tools (nhân sự): directory, own leave balance and leave requests, salaries (HR only).",
        runner,
    )

    @server.tool(name="directory", description=DIRECTORY_DESCRIPTION)
    async def directory(  # pyright: ignore[reportUnusedFunction]
        ctx: McpContext,
        query: Annotated[
            str,
            Field(
                max_length=200,
                description="Name, title, department, email or code, e.g. 'kỹ sư kết cấu' or 'Hùng'.",
            ),
        ],
    ) -> CallToolResult:
        async def handler(call: ToolCall) -> ToolOutput:
            rows = await call.session.execute(_employees_query(query).limit(DIRECTORY_LIMIT))
            with_phone = call.ctx.role in PHONE_ROLES
            employees: list[dict[str, Any]] = []
            for employee, department in rows.tuples():
                item: dict[str, Any] = {
                    "code": employee.code,
                    "full_name": employee.full_name,
                    "title": employee.title,
                    "department": department,
                    "email": employee.email,
                }
                if with_phone:
                    item["phone"] = employee.phone
                employees.append(item)
            return json_output({"query": query, "employees": employees})

        return await runner.run(ctx, "hr.directory", {"query": query}, handler)

    @server.tool(name="my_leave_balance", description=LEAVE_BALANCE_DESCRIPTION)
    async def my_leave_balance(ctx: McpContext) -> CallToolResult:  # pyright: ignore[reportUnusedFunction]
        async def handler(call: ToolCall) -> ToolOutput:
            return json_output(await _balance(call.session, call.ctx, LEAVE_YEAR))

        return await runner.run(ctx, "hr.my_leave_balance", {}, handler)

    @server.tool(name="submit_leave_request", description=SUBMIT_LEAVE_DESCRIPTION)
    async def submit_leave_request(  # pyright: ignore[reportUnusedFunction]
        ctx: McpContext,
        from_date: Annotated[date, Field(description="First day of leave, ISO date YYYY-MM-DD.")],
        to_date: Annotated[date, Field(description="Last day of leave (inclusive), ISO date YYYY-MM-DD.")],
        reason: Annotated[
            str, Field(min_length=1, max_length=500, description="Reason for the leave (lý do nghỉ).")
        ],
    ) -> CallToolResult:
        args = {"from_date": from_date, "to_date": to_date, "reason": reason}

        async def handler(call: ToolCall) -> ToolOutput:
            if to_date < from_date:
                raise InvalidInput("Ngày kết thúc phải sau hoặc trùng ngày bắt đầu.")
            if from_date.year != to_date.year:
                raise InvalidInput("Đơn nghỉ phép phải nằm trong cùng một năm; hãy tách thành hai đơn.")
            if (to_date - from_date).days + 1 > MAX_LEAVE_SPAN_DAYS:
                raise InvalidInput(f"Mỗi đơn nghỉ phép tối đa {MAX_LEAVE_SPAN_DAYS} ngày.")
            days = working_days(from_date, to_date)
            if days == 0:
                raise InvalidInput("Khoảng thời gian đã chọn không có ngày làm việc nào (thứ Hai–thứ Sáu).")
            balance = await _balance(call.session, call.ctx, from_date.year, lock=True)
            if days > balance["remaining"]:
                raise InvalidInput(
                    f"Không đủ ngày phép: đơn cần {days} ngày làm việc, "
                    f"bạn còn {balance['remaining']:g} ngày."
                )
            assert call.ctx.employee_id is not None  # checked by _balance
            request = LeaveRequest(
                id=uuid.uuid4(),
                employee_id=call.ctx.employee_id,
                from_date=from_date,
                to_date=to_date,
                reason=reason.strip(),
                status="pending",
                created_by_run=await call.existing_run_id(),
            )
            call.session.add(request)
            await call.session.flush()
            return json_output(
                {
                    "id": request.id,
                    "from_date": from_date,
                    "to_date": to_date,
                    "working_days": days,
                    "reason": request.reason,
                    "status": request.status,
                    "remaining_after": balance["remaining"] - days,
                }
            )

        return await runner.run(ctx, "hr.submit_leave_request", args, handler)

    @server.tool(name="get_salary", description=SALARY_DESCRIPTION)
    async def get_salary(  # pyright: ignore[reportUnusedFunction]
        ctx: McpContext,
        employee_query: Annotated[
            str,
            Field(min_length=1, max_length=200, description="Employee name, code (e.g. NV003) or email."),
        ],
    ) -> CallToolResult:
        async def handler(call: ToolCall) -> ToolOutput:
            rows = await call.session.execute(
                select(Employee, Department.name, Salary)
                .join(Department, Department.id == Employee.department_id)
                .join(Salary, Salary.employee_id == Employee.id)
                .where(_employee_match(employee_query))
                .order_by(Employee.code)
                .limit(SALARY_LIMIT)
            )
            employees = [
                {
                    "code": employee.code,
                    "full_name": employee.full_name,
                    "title": employee.title,
                    "department": department,
                    "base_salary_vnd": salary.base_salary_vnd,
                    "allowance_vnd": salary.allowance_vnd,
                    "updated_at": salary.updated_at,
                }
                for employee, department, salary in rows.tuples()
            ]
            if not employees:
                raise NotFound(f"Không tìm thấy nhân viên khớp với “{employee_query}”.")
            return json_output({"query": employee_query, "employees": employees})

        return await runner.run(ctx, "hr.get_salary", {"employee_query": employee_query}, handler)

    return server
