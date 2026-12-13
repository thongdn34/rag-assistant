"""Organization and HR tables: departments, users, employees, leave, salaries."""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Double,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models._types import CreatedAt, UuidPk, in_check, text_array
from app.models.base import Base

ROLES = ("engineer", "hr", "admin")
LEAVE_REQUEST_STATUSES = ("pending", "approved", "rejected", "cancelled")


class Department(Base):
    __tablename__ = "departments"

    id: Mapped[UuidPk]
    code: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    monthly_token_budget: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))

    __table_args__ = (CheckConstraint("monthly_token_budget >= 0", name="budget_non_negative"),)


class Employee(Base):
    __tablename__ = "employees"

    id: Mapped[UuidPk]
    code: Mapped[str] = mapped_column(Text, unique=True)
    full_name: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    department_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("departments.id", ondelete="RESTRICT"), index=True
    )
    email: Mapped[str] = mapped_column(Text, unique=True)
    phone: Mapped[str | None] = mapped_column(Text)


class User(Base):
    __tablename__ = "users"

    id: Mapped[UuidPk]
    username: Mapped[str] = mapped_column(Text, unique=True)
    full_name: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    department_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("departments.id", ondelete="RESTRICT"), index=True
    )
    employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("employees.id", ondelete="SET NULL"), unique=True
    )
    project_codes: Mapped[list[str]] = mapped_column(text_array(), server_default=text("'{}'"))
    acl_groups: Mapped[list[str]] = mapped_column(text_array(), server_default=text("'{}'"))
    created_at: Mapped[CreatedAt]
    # SSO identity (SPEC §7): both set for users provisioned from the directory, never for demo accounts.
    external_issuer: Mapped[str | None] = mapped_column(Text)
    external_id: Mapped[str | None] = mapped_column(Text)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    directory_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(in_check("role", ROLES), name="role"),
        CheckConstraint("(external_issuer IS NULL) = (external_id IS NULL)", name="external_identity"),
        UniqueConstraint("external_issuer", "external_id"),
    )


class LeaveBalance(Base):
    __tablename__ = "leave_balances"

    employee_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True
    )
    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    total: Mapped[float] = mapped_column(Double)
    used: Mapped[float] = mapped_column(Double, server_default=text("0"))

    __table_args__ = (CheckConstraint("total >= 0 AND used >= 0", name="non_negative"),)


class LeaveRequest(Base):
    __tablename__ = "leave_requests"

    id: Mapped[UuidPk]
    employee_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("employees.id", ondelete="CASCADE"), index=True
    )
    from_date: Mapped[date] = mapped_column(Date)
    to_date: Mapped[date] = mapped_column(Date)
    reason: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    created_by_run: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("runs.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        CheckConstraint(in_check("status", LEAVE_REQUEST_STATUSES), name="status"),
        CheckConstraint("to_date >= from_date", name="date_range"),
    )


class Salary(Base):
    """HR-only. Values must never reach audit rows or step summaries (policy.redact)."""

    __tablename__ = "salaries"

    employee_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True
    )
    base_salary_vnd: Mapped[int] = mapped_column(BigInteger)
    allowance_vnd: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (CheckConstraint("base_salary_vnd >= 0 AND allowance_vnd >= 0", name="non_negative"),)
