"""Every MCP tool called through the real streamable-HTTP MCP client against the in-process mcp app,
with engineer / hr / admin service tokens (hash embeddings, mock LLM, throwaway Postgres DB)."""

import asyncio
import json
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp.types import CallToolResult
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette

from app.core.fencing import UNTRUSTED_NOTICE
from app.core.security import args_sha256, create_service_token, create_user_token
from app.core.settings import get_settings
from app.embeddings import HashEmbeddings
from app.extraction.schema import AcceptanceRecord
from app.ingestion import ingest_document
from app.models import AcceptanceRecord as AcceptanceRecordRow
from app.models import AuditLog, Document, LeaveRequest, Rfi, Run, UsedApproval, User
from app.policy import UserContext
from scripts.seed import seed_documents
from tests.db.conftest import user_context
from tests.mcp_client import call_tool, text_of

REBAR = "method-statement-rebar.pdf"
LEAVE = "hr-leave-policy.pdf"
SALARY = "hr-salary-policy.pdf"
SAFETY_B = "safety-plan-mhc-b.pdf"
TEXT_DOCS = {REBAR, LEAVE, SALARY, SAFETY_B}
ACCEPTANCE_ORIGINAL = "originals/bbnt-mhc-a-001.pdf"
ACCEPTANCE_TRUTH = "acceptance/bbnt-mhc-a-001.json"
SALARY_VALUES = ("45000000", "45,000,000", "45.000.000", "8000000", "22000000")


@pytest.fixture
async def users(session: AsyncSession, seeded: None) -> dict[str, UserContext]:
    return {name: await user_context(session, name) for name in ("an.nguyen", "lan.tran", "minh.le")}


@pytest.fixture
async def docs(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None, offline_env: Path
) -> dict[str, Document]:
    async with sessionmaker() as s:
        rows = await seed_documents(s, only=TEXT_DOCS, embeddings=HashEmbeddings())
    return {doc.filename: doc for doc in rows}


@pytest.fixture
async def acceptance_doc(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None, offline_env: Path
) -> Document:
    """Text-layer original of seed acceptance record 001 (no Tesseract needed), as an MHC-A document."""
    path = get_settings().seed_dir / ACCEPTANCE_ORIGINAL
    async with sessionmaker() as s:
        admin_id = (await s.execute(select(User.id).where(User.username == "minh.le"))).scalar_one()
        doc = await ingest_document(
            s,
            file_path=path,
            title="Biên bản nghiệm thu 001",
            filename=path.name,
            mime="application/pdf",
            project_code="MHC-A",
            doc_type="acceptance_record",
            acl_group="project-MHC-A",
            uploaded_by=admin_id,
            embeddings=HashEmbeddings(),
        )
    assert doc.status == "ready"
    return doc


def _token(ctx: UserContext, run_id: uuid.UUID | None = None, **approval: Any) -> str:
    return create_service_token(ctx, run_id or uuid.uuid4(), **approval)


def _approved(
    ctx: UserContext,
    tool: str,
    args: dict[str, Any],
    *,
    run_id: uuid.UUID | None = None,
    approval_id: uuid.UUID | None = None,
) -> str:
    """Service token approving `tool` for exactly `args` (what the agent mints after the user approved)."""
    return _token(
        ctx,
        run_id,
        approved_tool=tool,
        approval_id=approval_id or uuid.uuid4(),
        approved_args_sha256=args_sha256(args),
    )


async def _audit_rows(session: AsyncSession, run_id: uuid.UUID) -> list[AuditLog]:
    rows = await session.execute(select(AuditLog).where(AuditLog.run_id == run_id).order_by(AuditLog.ts))
    return list(rows.scalars())


def _error_code(result: CallToolResult) -> str:
    assert result.isError, text_of(result)
    assert result.structuredContent is not None
    return str(result.structuredContent["error"]["code"])


def _data(result: CallToolResult) -> dict[str, Any]:
    assert not result.isError, text_of(result)
    assert result.structuredContent is not None
    assert json.loads(text_of(result)) == result.structuredContent
    return result.structuredContent


# --- authentication ------------------------------------------------------------------------------


async def test_missing_or_wrong_token_is_rejected_and_audited(
    mcp_app: Starlette, users: dict[str, UserContext], session: AsyncSession
) -> None:
    result = await call_tool(mcp_app, None, "hr", "directory", {"query": "An"})
    assert _error_code(result) == "unauthenticated"
    # A portal (user) token is not a service token.
    result = await call_tool(
        mcp_app, create_user_token(users["an.nguyen"]), "hr", "directory", {"query": "An"}
    )
    assert _error_code(result) == "unauthenticated"
    rows = (
        await session.execute(
            select(AuditLog).where(AuditLog.detail == "unauthenticated", AuditLog.tool == "hr.directory")
        )
    ).scalars()
    assert len(list(rows)) >= 2


# --- docs ----------------------------------------------------------------------------------------


async def test_docs_search_is_fenced_citable_and_acl_filtered(
    mcp_app: Starlette, users: dict[str, UserContext], docs: dict[str, Document], session: AsyncSession
) -> None:
    run_id = uuid.uuid4()
    result = await call_tool(
        mcp_app,
        _token(users["an.nguyen"], run_id),
        "docs",
        "search",
        {"query": "lương cơ bản phụ cấp cốt thép nghỉ phép", "k": 10},
    )
    assert not result.isError, text_of(result)
    text = text_of(result)
    assert text.startswith(UNTRUSTED_NOTICE)
    data = result.structuredContent
    assert data is not None and data["hits"]
    for hit in data["hits"]:
        assert set(hit) == {"document_id", "title", "page_no", "score", "snippet"}
        assert f'<untrusted_document cite="doc:{hit["document_id"]}#p{hit["page_no"]}"' in text
    assert text.count("<untrusted_document ") == len(data["hits"])
    assert text.count("</untrusted_document>") == len(data["hits"])
    seen = {hit["document_id"] for hit in data["hits"]}
    assert str(docs[SALARY].id) not in seen  # hr-confidential
    assert str(docs[SAFETY_B].id) not in seen  # project-MHC-B
    [row] = await _audit_rows(session, run_id)
    assert (row.event, row.tool, row.source, row.role) == ("tool_call", "docs.search", "mcp", "engineer")
    assert row.result_hash is not None

    # Searching another project's documents is denied, not silently empty.
    result = await call_tool(
        mcp_app, _token(users["an.nguyen"]), "docs", "search", {"query": "an toàn", "project_code": "MHC-B"}
    )
    assert _error_code(result) == "denied"
    # HR reads the salary policy.
    result = await call_tool(
        mcp_app, _token(users["lan.tran"]), "docs", "search", {"query": "chính sách lương"}
    )
    assert str(docs[SALARY].id) in {hit["document_id"] for hit in _data_hits(result)}


def _data_hits(result: CallToolResult) -> list[dict[str, Any]]:
    assert not result.isError, text_of(result)
    assert result.structuredContent is not None
    return list(result.structuredContent["hits"])


async def test_docs_get_page(
    mcp_app: Starlette, users: dict[str, UserContext], docs: dict[str, Document], session: AsyncSession
) -> None:
    rebar = docs[REBAR]
    result = await call_tool(
        mcp_app, _token(users["an.nguyen"]), "docs", "get_page", {"document_id": str(rebar.id), "page_no": 2}
    )
    assert not result.isError, text_of(result)
    assert f'<untrusted_document cite="doc:{rebar.id}#p2"' in text_of(result)
    assert result.structuredContent == {
        "document_id": str(rebar.id),
        "title": rebar.title,
        "page_no": 2,
        "page_count": rebar.page_count,
        "ocr_confidence": None,
    }
    missing = await call_tool(
        mcp_app, _token(users["an.nguyen"]), "docs", "get_page", {"document_id": str(rebar.id), "page_no": 99}
    )
    assert _error_code(missing) == "not_found"

    run_id = uuid.uuid4()
    salary_doc = docs[SALARY]
    denied = await call_tool(
        mcp_app,
        _token(users["an.nguyen"], run_id),
        "docs",
        "get_page",
        {"document_id": str(salary_doc.id), "page_no": 1},
    )
    assert _error_code(denied) == "denied"
    assert "lương" not in text_of(denied).lower()
    [row] = await _audit_rows(session, run_id)
    assert row.event == "tool_denied"


# --- hr ------------------------------------------------------------------------------------------


async def test_hr_directory_hides_phone_and_salary_from_engineers(
    mcp_app: Starlette, users: dict[str, UserContext]
) -> None:
    engineer = _data(
        await call_tool(mcp_app, _token(users["an.nguyen"]), "hr", "directory", {"query": "ky su ket cau"})
    )
    names = {e["full_name"] for e in engineer["employees"]}
    assert names == {"Võ Thị Hồng Nhung", "Phan Thị Mai"}
    for employee in engineer["employees"]:
        assert set(employee) == {"code", "full_name", "title", "department", "email"}
    hr = _data(await call_tool(mcp_app, _token(users["lan.tran"]), "hr", "directory", {"query": "Hùng"}))
    [hung] = hr["employees"]
    assert hung["phone"] == "0901 234 502"
    assert not any("salary" in key for key in hung)


async def test_hr_my_leave_balance(mcp_app: Starlette, users: dict[str, UserContext]) -> None:
    data = _data(await call_tool(mcp_app, _token(users["an.nguyen"]), "hr", "my_leave_balance"))
    assert data["employee_code"] == "NV001"
    assert (data["year"], data["total"], data["used"]) == (2026, 12, 4)
    assert data["remaining"] == data["total"] - data["used"] - data["pending"]


async def test_hr_get_salary_denied_for_engineer_allowed_for_hr_and_never_audited(
    mcp_app: Starlette, users: dict[str, UserContext], session: AsyncSession
) -> None:
    run_id = uuid.uuid4()
    denied = await call_tool(
        mcp_app, _token(users["an.nguyen"], run_id), "hr", "get_salary", {"employee_query": "Phạm Đức Hùng"}
    )
    assert _error_code(denied) == "denied"
    assert "Kỹ sư" in text_of(denied)
    assert not any(value in text_of(denied) for value in SALARY_VALUES)
    [row] = await _audit_rows(session, run_id)
    assert (row.event, row.tool, row.role) == ("tool_denied", "hr.get_salary", "engineer")

    run_id = uuid.uuid4()
    allowed = _data(
        await call_tool(
            mcp_app,
            _token(users["lan.tran"], run_id),
            "hr",
            "get_salary",
            {"employee_query": "Phạm Đức Hùng"},
        )
    )
    [hung] = allowed["employees"]
    assert (hung["code"], hung["base_salary_vnd"], hung["allowance_vnd"]) == ("NV002", 45_000_000, 8_000_000)
    [row] = await _audit_rows(session, run_id)
    assert (row.event, row.tool, row.role) == ("tool_call", "hr.get_salary", "hr")
    assert row.result_hash is not None

    rows = (await session.execute(select(AuditLog).where(AuditLog.tool == "hr.get_salary"))).scalars().all()
    stored = json.dumps([[r.args_redacted, r.detail] for r in rows], ensure_ascii=False)
    assert not any(value in stored for value in SALARY_VALUES)


async def test_submit_leave_request_requires_approval_claim(
    mcp_app: Starlette, users: dict[str, UserContext], session: AsyncSession
) -> None:
    an = users["an.nguyen"]
    args = {"from_date": "2026-12-14", "to_date": "2026-12-15", "reason": "Việc gia đình"}
    run_id = uuid.uuid4()
    rejected = await call_tool(mcp_app, _token(an, run_id), "hr", "submit_leave_request", args)
    assert _error_code(rejected) == "denied"
    assert "phê duyệt" in text_of(rejected)
    [row] = await _audit_rows(session, run_id)
    assert (row.event, row.detail) == ("tool_denied", "approval required")

    # Approval for a different tool does not count.
    wrong = _approved(an, "project.create_rfi", args)
    assert _error_code(await call_tool(mcp_app, wrong, "hr", "submit_leave_request", args)) == "denied"

    # Approval of other arguments does not count either (the user approved a different request).
    run_id = uuid.uuid4()
    approval_id = uuid.uuid4()
    other = {**args, "to_date": "2026-12-18"}
    tampered = _approved(an, "hr.submit_leave_request", other, run_id=run_id, approval_id=approval_id)
    result = await call_tool(mcp_app, tampered, "hr", "submit_leave_request", args)
    assert _error_code(result) == "denied"
    assert "khác với nội dung người dùng đã phê duyệt" in text_of(result)
    [row] = await _audit_rows(session, run_id)
    assert row.event == "tool_denied"
    assert row.detail == f"approval_id={approval_id}; arguments differ from the approved ones"

    before = await session.scalar(select(func.count()).select_from(LeaveRequest))
    approval_id = uuid.uuid4()
    run_id = uuid.uuid4()
    token = _approved(an, "hr.submit_leave_request", args, run_id=run_id, approval_id=approval_id)
    data = _data(await call_tool(mcp_app, token, "hr", "submit_leave_request", args))
    assert (data["working_days"], data["status"]) == (2, "pending")
    assert await session.scalar(select(func.count()).select_from(LeaveRequest)) == (before or 0) + 1
    request = await session.get(LeaveRequest, uuid.UUID(data["id"]))
    assert request is not None and request.employee_id == an.employee_id and request.created_by_run is None
    [row] = await _audit_rows(session, run_id)
    assert (row.event, row.detail) == ("tool_call", f"approval_id={approval_id}")

    # More working days than the remaining balance → invalid, nothing written.
    too_long = {"from_date": "2026-12-01", "to_date": "2026-12-31", "reason": "Nghỉ dài"}
    token = _approved(an, "hr.submit_leave_request", too_long)
    result = await call_tool(mcp_app, token, "hr", "submit_leave_request", too_long)
    assert _error_code(result) == "invalid"
    assert "Không đủ ngày phép" in text_of(result)
    backwards = {"from_date": "2026-12-15", "to_date": "2026-12-14", "reason": "x"}
    token = _approved(an, "hr.submit_leave_request", backwards)
    assert _error_code(await call_tool(mcp_app, token, "hr", "submit_leave_request", backwards)) == "invalid"


# --- project -------------------------------------------------------------------------------------


async def test_project_reads_respect_project_access(
    mcp_app: Starlette, users: dict[str, UserContext]
) -> None:
    an, lan, minh = users["an.nguyen"], users["lan.tran"], users["minh.le"]
    project = _data(await call_tool(mcp_app, _token(an), "project", "get_project", {"project_code": "MHC-A"}))
    assert project["code"] == "MHC-A" and project["open_rfis"] >= 1
    assert _error_code(
        await call_tool(mcp_app, _token(an), "project", "get_project", {"project_code": "MHC-B"})
    ) == ("denied")
    assert _data(await call_tool(mcp_app, _token(minh), "project", "get_project", {"project_code": "MHC-B"}))

    rfis = _data(
        await call_tool(
            mcp_app, _token(an), "project", "list_rfis", {"project_code": "MHC-A", "status": "open"}
        )
    )
    assert rfis["rfis"] and all(r["status"] == "open" for r in rfis["rfis"])
    hr_denied = await call_tool(mcp_app, _token(lan), "project", "list_rfis", {"project_code": "MHC-A"})
    assert _error_code(hr_denied) == "denied"
    assert "Nhân sự" in text_of(hr_denied)
    bad_status = await call_tool(
        mcp_app, _token(an), "project", "list_rfis", {"project_code": "MHC-A", "status": "x"}
    )
    assert _error_code(bad_status) == "invalid"

    progress = _data(
        await call_tool(mcp_app, _token(an), "project", "get_progress", {"project_code": "MHC-A"})
    )
    assert progress["items"]
    for item in progress["items"]:
        assert item["variance_pct"] == round(item["actual_pct"] - item["planned_pct"], 1)


async def test_create_rfi_with_and_without_approval(
    mcp_app: Starlette, users: dict[str, UserContext], session: AsyncSession
) -> None:
    an = users["an.nguyen"]
    args = {
        "project_code": "MHC-A",
        "title": "Sai lệch cao độ cốt thép tầng 5",
        "description": "Cao độ cốt thép sàn tầng 5 trục B-C lệch 15 mm so với bản vẽ.",
        "due_date": (date.today() + timedelta(days=7)).isoformat(),
    }
    assert _error_code(await call_tool(mcp_app, _token(an), "project", "create_rfi", args)) == "denied"

    run = Run(id=uuid.uuid4(), user_id=an.user_id)
    session.add(run)
    await session.commit()
    last = await session.scalar(select(func.max(Rfi.number)).where(Rfi.project_code == "MHC-A"))
    approval_id = uuid.uuid4()
    token = _approved(an, "project.create_rfi", args, run_id=run.id, approval_id=approval_id)
    data = _data(await call_tool(mcp_app, token, "project", "create_rfi", args))
    assert (data["number"], data["status"], data["project_code"]) == ((last or 0) + 1, "open", "MHC-A")
    rfi = await session.get(Rfi, uuid.UUID(data["id"]))
    assert rfi is not None
    assert (rfi.raised_by, rfi.created_by_run) == (an.employee_id, run.id)
    [row] = await _audit_rows(session, run.id)
    assert (row.event, row.tool, row.detail) == (
        "tool_call",
        "project.create_rfi",
        f"approval_id={approval_id}",
    )

    # Approved, but for another project's data → denied by the per-record check, nothing written.
    other_args = {**args, "project_code": "MHC-B"}
    token = _approved(an, "project.create_rfi", other_args)
    other = await call_tool(mcp_app, token, "project", "create_rfi", other_args)
    assert _error_code(other) == "denied"
    assert "MHC-B" in text_of(other)
    assert await session.scalar(select(func.count()).select_from(Rfi).where(Rfi.project_code == "MHC-B")) == 2


async def test_extract_then_save_acceptance_record(
    mcp_app: Starlette, users: dict[str, UserContext], acceptance_doc: Document, session: AsyncSession
) -> None:
    an, lan = users["an.nguyen"], users["lan.tran"]
    truth = AcceptanceRecord.model_validate_json(
        (get_settings().seed_dir / ACCEPTANCE_TRUTH).read_text("utf-8")
    )

    result = await call_tool(
        mcp_app, _token(an), "extract", "acceptance_record", {"document_id": str(acceptance_doc.id)}
    )
    assert not result.isError, text_of(result)
    assert text_of(result).startswith(UNTRUSTED_NOTICE)
    data = result.structuredContent
    assert data is not None
    assert AcceptanceRecord.model_validate(data["record"]) == truth
    assert set(data["confidences"].values()) == {0.95}
    assert data["warnings"] == []
    hr_denied = await call_tool(
        mcp_app, _token(lan), "extract", "acceptance_record", {"document_id": str(acceptance_doc.id)}
    )
    assert _error_code(hr_denied) == "denied"

    args = {
        "project_code": "MHC-A",
        "document_id": str(acceptance_doc.id),
        "record": truth.model_dump(mode="json"),
    }
    assert (
        _error_code(await call_tool(mcp_app, _token(an), "project", "save_acceptance_record", args))
        == "denied"
    )
    token = _approved(an, "project.save_acceptance_record", args)
    saved = _data(await call_tool(mcp_app, token, "project", "save_acceptance_record", args))
    assert saved["document_id"] == str(acceptance_doc.id)
    row = await session.get(AcceptanceRecordRow, uuid.UUID(saved["id"]))
    assert row is not None and row.created_by == an.user_id
    assert AcceptanceRecord.model_validate(row.data) == truth

    mismatched = {**args, "record": {**args["record"], "project_code": "MHC-B"}}
    # The token approved `args`, not `mismatched` → denied before the handler runs.
    result = await call_tool(mcp_app, token, "project", "save_acceptance_record", mismatched)
    assert _error_code(result) == "denied"
    token = _approved(an, "project.save_acceptance_record", mismatched)
    result = await call_tool(mcp_app, token, "project", "save_acceptance_record", mismatched)
    assert _error_code(result) == "invalid"


# --- invalid arguments and single-use approvals ---------------------------------------------------


async def test_invalid_arguments_are_audited(
    mcp_app: Starlette, users: dict[str, UserContext], session: AsyncSession
) -> None:
    an = users["an.nguyen"]
    before = await session.scalar(select(func.count()).select_from(Rfi))

    # An approved write that fails the schema: nothing runs, one row under its approval.
    args = {"project_code": "MHC-A", "title": "x" * 700, "description": "Cao độ lệch 15 mm."}
    run_id, approval_id = uuid.uuid4(), uuid.uuid4()
    token = _approved(an, "project.create_rfi", args, run_id=run_id, approval_id=approval_id)
    result = await call_tool(mcp_app, token, "project", "create_rfi", args)
    assert _error_code(result) == "invalid"
    assert "title" in text_of(result) and "xxx" not in text_of(result)
    [row] = await _audit_rows(session, run_id)
    assert (row.event, row.tool) == ("tool_call", "project.create_rfi")
    assert row.detail is not None and row.detail.startswith(f"approval_id={approval_id}; error: ")
    assert (
        row.args_redacted is not None and row.args_redacted["title"] == "x" * 500
    )  # cut: no schema bounded it
    assert await session.scalar(select(func.count()).select_from(Rfi)) == before

    # A tool the role may not call is a denial, whatever its arguments look like.
    run_id = uuid.uuid4()
    result = await call_tool(mcp_app, _token(an, run_id), "hr", "get_salary", {"query": ""})
    assert _error_code(result) == "denied"
    [row] = await _audit_rows(session, run_id)
    assert (row.event, row.tool) == ("tool_denied", "hr.get_salary")

    # So is a write nobody approved, and a call without a token.
    run_id = uuid.uuid4()
    result = await call_tool(mcp_app, _token(an, run_id), "project", "create_rfi", {"project_code": []})
    assert _error_code(result) == "denied"
    [row] = await _audit_rows(session, run_id)
    assert (row.event, row.detail) == ("tool_denied", "approval required")

    unauthenticated = select(func.count()).select_from(AuditLog).where(AuditLog.detail == "unauthenticated")
    count = await session.scalar(unauthenticated)
    result = await call_tool(mcp_app, None, "docs", "search", {"query": "a", "k": 999})
    assert _error_code(result) == "unauthenticated"
    assert await session.scalar(unauthenticated) == (count or 0) + 1


@pytest.mark.parametrize("together", [False, True], ids=["one after another", "at once"])
async def test_one_approval_writes_once(
    mcp_app: Starlette, users: dict[str, UserContext], session: AsyncSession, together: bool
) -> None:
    an = users["an.nguyen"]
    title = f"Một phê duyệt, một lần ghi (together={together})"
    args = {"project_code": "MHC-A", "title": title, "description": "Kiểm tra."}
    run_id, approval_id = uuid.uuid4(), uuid.uuid4()
    token = _approved(an, "project.create_rfi", args, run_id=run_id, approval_id=approval_id)

    async def once() -> CallToolResult:
        return await call_tool(mcp_app, token, "project", "create_rfi", args)

    if together:
        results = list(await asyncio.gather(once(), once(), once()))
    else:
        results = [await once(), await once(), await once()]

    assert sorted(result.isError for result in results) == [False, True, True]
    assert all(_error_code(result) == "denied" for result in results if result.isError)
    count = select(func.count()).select_from(Rfi).where(Rfi.title == title)
    assert await session.scalar(count) == 1
    await session.execute(delete(Rfi).where(Rfi.title == title))  # others count the project's RFIs
    await session.commit()
    rows = await _audit_rows(session, run_id)
    assert sorted(row.event for row in rows) == ["tool_call", "tool_denied", "tool_denied"]
    assert {row.detail for row in rows if row.event == "tool_denied"} == {
        f"approval_id={approval_id}; approval already used"
    }


async def test_a_write_that_fails_does_not_use_up_its_approval(
    mcp_app: Starlette, users: dict[str, UserContext], session: AsyncSession
) -> None:
    an = users["an.nguyen"]
    args = {"from_date": "2026-12-15", "to_date": "2026-12-14", "reason": "Sai thứ tự ngày"}
    approval_id = uuid.uuid4()
    token = _approved(an, "hr.submit_leave_request", args, approval_id=approval_id)
    result = await call_tool(mcp_app, token, "hr", "submit_leave_request", args)
    assert _error_code(result) == "invalid"
    assert await session.get(UsedApproval, approval_id) is None
