"""Seed the database with fictional MHC reference data and the `data/seed` documents. Idempotent.

Reference data upserts on natural keys; documents (`SEED_DIR/manifest.yaml`) dedupe on their sha256.

Run: `uv run python -m scripts.seed` (host, from backend/) or `python -m scripts.seed` (api container).
Re-running resets seeded rows to their seed values; rows created during demos (new RFIs, leave
requests, runs, audit) are left alone.
"""

import asyncio
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import dispose_engine, get_sessionmaker
from app.core.settings import get_settings
from app.embeddings import Embeddings
from app.ingestion import ingest_document, sniff_mime
from app.ingestion.pipeline import sha256_file
from app.llm.structured import MockStructuredLLM, generate_structured
from app.meetings.schema import MinutesDraft
from app.meetings.service import (
    SYSTEM,
    assemble_minutes,
    build_prompt,
    directory,
    mock_context,
    project_rfis,
    register_meeting,
    transcript_lines,
)
from app.models import (
    Base,
    Department,
    Document,
    Employee,
    LeaveBalance,
    Meeting,
    ProgressItem,
    Project,
    Rfi,
    Salary,
    User,
)
from app.policy import ACL_GROUPS
from app.transcription import MockTranscriber, load_samples, sniff_audio

LEAVE_YEAR = 2026

DEPARTMENTS: list[dict[str, Any]] = [
    {"code": "construction", "name": "Khối Thi công", "monthly_token_budget": 2_000_000},
    {"code": "hr", "name": "Phòng Nhân sự", "monthly_token_budget": 1_000_000},
    {"code": "it", "name": "Phòng CNTT", "monthly_token_budget": 1_000_000},
]


@dataclass(frozen=True)
class EmployeeSeed:
    code: str
    full_name: str
    title: str
    department: str
    email_local: str
    phone: str
    base_salary_vnd: int
    allowance_vnd: int
    leave_total: float
    leave_used: float


EMPLOYEES: list[EmployeeSeed] = [
    # Khối Thi công
    EmployeeSeed("NV001", "Nguyễn Văn An", "Kỹ sư công trường", "construction", "an.nguyen",
                 "0901 234 501", 22_000_000, 3_000_000, 12, 4),
    EmployeeSeed("NV002", "Phạm Đức Hùng", "Chỉ huy trưởng", "construction", "hung.pham",
                 "0901 234 502", 45_000_000, 8_000_000, 15, 6),
    EmployeeSeed("NV003", "Võ Thị Hồng Nhung", "Kỹ sư kết cấu", "construction", "nhung.vo",
                 "0901 234 503", 26_000_000, 3_000_000, 12, 2),
    EmployeeSeed("NV004", "Đặng Minh Tuấn", "Giám sát an toàn", "construction", "tuan.dang",
                 "0901 234 504", 18_000_000, 2_500_000, 12, 5),
    EmployeeSeed("NV005", "Bùi Quốc Bảo", "Kỹ sư QA/QC", "construction", "bao.bui",
                 "0901 234 505", 24_000_000, 3_000_000, 12, 3),
    EmployeeSeed("NV006", "Huỳnh Thanh Tâm", "Chỉ huy trưởng", "construction", "tam.huynh",
                 "0901 234 506", 44_000_000, 8_000_000, 14, 7),
    EmployeeSeed("NV007", "Ngô Thị Thu Trang", "Kỹ sư dự toán", "construction", "trang.ngo",
                 "0901 234 507", 23_000_000, 2_000_000, 12, 1),
    EmployeeSeed("NV008", "Trương Văn Phúc", "Kỹ sư MEP", "construction", "phuc.truong",
                 "0901 234 508", 25_000_000, 3_000_000, 12, 6),
    EmployeeSeed("NV009", "Lý Hoàng Nam", "Giám sát an toàn", "construction", "nam.ly",
                 "0901 234 509", 17_500_000, 2_500_000, 12, 0),
    EmployeeSeed("NV010", "Phan Thị Mai", "Kỹ sư kết cấu", "construction", "mai.phan",
                 "0901 234 510", 25_500_000, 3_000_000, 12, 8),
    EmployeeSeed("NV011", "Đỗ Văn Khánh", "Kỹ sư trắc đạc", "construction", "khanh.do",
                 "0901 234 511", 20_000_000, 2_500_000, 12, 2),
    EmployeeSeed("NV012", "Vũ Thị Hạnh", "Thư ký công trường", "construction", "hanh.vu",
                 "0901 234 512", 14_000_000, 1_500_000, 12, 3),
    # Phòng Nhân sự
    EmployeeSeed("NV013", "Trần Thị Lan", "Chuyên viên nhân sự", "hr", "lan.tran",
                 "0901 234 513", 19_000_000, 2_000_000, 12, 5),
    EmployeeSeed("NV014", "Nguyễn Thị Hoa", "Trưởng phòng Nhân sự", "hr", "hoa.nguyen",
                 "0901 234 514", 38_000_000, 5_000_000, 14, 4),
    EmployeeSeed("NV015", "Lê Văn Đạt", "Chuyên viên tiền lương", "hr", "dat.le",
                 "0901 234 515", 18_500_000, 2_000_000, 12, 2),
    EmployeeSeed("NV016", "Hoàng Thị Yến", "Chuyên viên tuyển dụng", "hr", "yen.hoang",
                 "0901 234 516", 17_000_000, 1_500_000, 12, 6),
    # Phòng CNTT
    EmployeeSeed("NV017", "Lê Quang Minh", "Quản trị hệ thống", "it", "minh.le",
                 "0901 234 517", 30_000_000, 3_000_000, 12, 3),
    EmployeeSeed("NV018", "Cao Văn Long", "Trưởng phòng CNTT", "it", "long.cao",
                 "0901 234 518", 42_000_000, 6_000_000, 14, 2),
    EmployeeSeed("NV019", "Mai Thị Ngọc", "Kỹ sư dữ liệu", "it", "ngoc.mai",
                 "0901 234 519", 28_000_000, 2_500_000, 12, 4),
    EmployeeSeed("NV020", "Tạ Đình Phong", "Chuyên viên hỗ trợ CNTT", "it", "phong.ta",
                 "0901 234 520", 16_000_000, 1_500_000, 12, 1),
]  # fmt: skip

USERS: list[dict[str, Any]] = [
    {
        "username": "an.nguyen",
        "employee_code": "NV001",
        "role": "engineer",
        "department": "construction",
        "project_codes": ["MHC-A"],
        "acl_groups": ["all-staff", "project-MHC-A"],
    },
    {
        "username": "lan.tran",
        "employee_code": "NV013",
        "role": "hr",
        "department": "hr",
        "project_codes": [],
        "acl_groups": ["all-staff", "hr-confidential"],
    },
    {
        "username": "minh.le",
        "employee_code": "NV017",
        "role": "admin",
        "department": "it",
        "project_codes": ["MHC-A", "MHC-B"],
        "acl_groups": list(ACL_GROUPS),
    },
]

PROJECTS: list[dict[str, Any]] = [
    {
        "code": "MHC-A",
        "name": "Chung cư Minh Họa Riverside",
        "location": "TP. Thủ Đức, TP.HCM",
        "status": "in_progress",
        "start_date": date(2026, 2, 2),
        "planned_end": date(2027, 12, 31),
    },
    {
        "code": "MHC-B",
        "name": "Nhà xưởng KCN Minh Họa",
        "location": "KCN Minh Họa, Bình Dương",
        "status": "in_progress",
        "start_date": date(2026, 6, 1),
        "planned_end": date(2027, 3, 31),
    },
]

# (wbs, name, planned_pct, actual_pct)
PROGRESS: dict[str, list[tuple[str, str, float, float]]] = {
    "MHC-A": [
        ("1.1", "Chuẩn bị mặt bằng, lán trại", 100, 100),
        ("2.1", "Thi công cọc khoan nhồi", 100, 100),
        ("2.2", "Đào đất hố móng, tường vây", 100, 100),
        ("3.1", "Cốt thép móng", 100, 100),
        ("3.2", "Bê tông móng", 100, 95),
        ("3.3", "Kết cấu tầng hầm", 90, 80),
        ("4.1", "Kết cấu thân tầng 1–3", 70, 62),
        ("4.2", "Kết cấu thân tầng 4–6", 35, 20),
        ("5.1", "Xây tường bao, tường ngăn", 10, 5),
        ("6.1", "Hệ thống MEP âm sàn", 15, 12),
    ],
    "MHC-B": [
        ("1.1", "San lấp mặt bằng", 100, 100),
        ("2.1", "Thi công cọc BTCT ly tâm", 100, 100),
        ("2.2", "Bê tông móng và giằng móng", 90, 85),
        ("3.1", "Lắp dựng kết cấu thép khung nhà xưởng", 55, 40),
        ("3.2", "Lợp mái tôn, xà gồ", 20, 10),
        ("4.1", "Nền bê tông nhà xưởng", 10, 0),
        ("5.1", "Hệ thống phòng cháy chữa cháy", 5, 0),
        ("5.2", "Điện động lực, chiếu sáng", 5, 2),
    ],
}

# (project, number, title, description, status, raised_by employee code, due date)
RFIS: list[tuple[str, int, str, str, str, str, date]] = [
    ("MHC-A", 1, "Làm rõ chiều dày lớp bê tông bảo vệ đài móng M3",
     "Bản vẽ KC-05 ghi 50 mm, thuyết minh kết cấu ghi 70 mm. Đề nghị TVTK xác nhận giá trị áp dụng.",
     "closed", "NV003", date(2026, 4, 15)),
    ("MHC-A", 2, "Xác nhận vị trí lỗ mở kỹ thuật sàn tầng 3 trục B–C",
     "Lỗ mở ống gió trên bản vẽ MEP lệch 400 mm so với bản vẽ kết cấu.",
     "open", "NV008", date(2026, 12, 18)),
    ("MHC-A", 3, "Đề xuất thay đổi phụ gia chống thấm bê tông tầng hầm",
     "Nhà cung cấp phụ gia theo chỉ định tạm hết hàng; đề xuất sản phẩm tương đương kèm chứng chỉ.",
     "open", "NV005", date(2026, 12, 20)),
    ("MHC-A", 4, "Làm rõ chi tiết neo thép chờ cột vách thang máy",
     "Chiều dài neo thép chờ tại vách thang máy chưa thể hiện trên bản vẽ KC-12.",
     "open", "NV010", date(2026, 12, 24)),
    ("MHC-B", 1, "Làm rõ loại tôn lợp mái và độ dốc mái nhà xưởng",
     "Bản vẽ kiến trúc ghi độ dốc 10%, bản vẽ kết cấu thép thể hiện 8%.",
     "closed", "NV006", date(2026, 9, 30)),
    ("MHC-B", 2, "Xác nhận khẩu độ kèo thép trục C–D",
     "Khẩu độ kèo trên bản vẽ chế tạo khác bản vẽ thiết kế cơ sở 300 mm.",
     "open", "NV006", date(2026, 12, 22)),
]  # fmt: skip


@dataclass(frozen=True)
class SeedSummary:
    counts: dict[str, int]
    unready: list[str] = field(default_factory=list[str])
    """Seed documents that were not indexed, as `filename: status`."""


async def _upsert(
    session: AsyncSession,
    model: type[Base],
    rows: list[dict[str, Any]],
    keys: list[str],
    *,
    only_update: ColumnElement[bool] | None = None,
) -> None:
    if not rows:
        return
    stmt = insert(model).values(rows)
    update_cols = {col: stmt.excluded[col] for col in rows[0] if col not in keys}
    stmt = (
        stmt.on_conflict_do_update(index_elements=keys, set_=update_cols, where=only_update)
        if update_cols
        else (stmt.on_conflict_do_nothing(index_elements=keys))
    )
    await session.execute(stmt)


async def _id_map(session: AsyncSession, column_key: Any, column_id: Any) -> dict[str, uuid.UUID]:
    result = await session.execute(select(column_key, column_id))
    return {key: value for key, value in result}


async def seed_reference_data(session: AsyncSession) -> None:
    """Departments, employees, users, leave balances, salaries, projects, progress items, RFIs."""
    sso = get_settings().sign_on == "oidc"
    await _upsert(session, Department, DEPARTMENTS, ["code"])
    dept_ids = await _id_map(session, Department.code, Department.id)

    await _upsert(
        session,
        Employee,
        [
            {
                "code": e.code,
                "full_name": e.full_name,
                "title": e.title,
                "department_id": dept_ids[e.department],
                "email": f"{e.email_local}@mhc.example",
                "phone": e.phone,
            }
            for e in EMPLOYEES
        ],
        ["code"],
    )
    emp_ids = await _id_map(session, Employee.code, Employee.id)
    names = {e.code: e.full_name for e in EMPLOYEES}

    await _upsert(
        session,
        User,
        [
            {
                "username": u["username"],
                "full_name": names[u["employee_code"]],
                "role": u["role"],
                "department_id": dept_ids[u["department"]],
                # With SSO the demo accounts cannot sign in; they only own the seeded documents, and must
                # not hold the employee records of real people.
                "employee_id": None if sso else emp_ids[u["employee_code"]],
                "project_codes": u["project_codes"],
                "acl_groups": u["acl_groups"],
            }
            for u in USERS
        ],
        ["username"],
        # Never turn a directory user who happens to have this username into a demo account.
        only_update=User.external_id.is_(None),
    )

    await _upsert(
        session,
        LeaveBalance,
        [
            {"employee_id": emp_ids[e.code], "year": LEAVE_YEAR, "total": e.leave_total, "used": e.leave_used}
            for e in EMPLOYEES
        ],
        ["employee_id", "year"],
    )
    await _upsert(
        session,
        Salary,
        [
            {
                "employee_id": emp_ids[e.code],
                "base_salary_vnd": e.base_salary_vnd,
                "allowance_vnd": e.allowance_vnd,
            }
            for e in EMPLOYEES
        ],
        ["employee_id"],
    )

    await _upsert(session, Project, PROJECTS, ["code"])
    await _upsert(
        session,
        ProgressItem,
        [
            {"project_code": code, "wbs": wbs, "name": name, "planned_pct": planned, "actual_pct": actual}
            for code, items in PROGRESS.items()
            for wbs, name, planned, actual in items
        ],
        ["project_code", "wbs"],
    )
    await _upsert(
        session,
        Rfi,
        [
            {
                "project_code": project,
                "number": number,
                "title": title,
                "description": description,
                "status": status,
                "raised_by": emp_ids[raised_by],
                "due_date": due,
            }
            for project, number, title, description, status, raised_by, due in RFIS
        ],
        ["project_code", "number"],
    )


@dataclass(frozen=True)
class ManifestDocument:
    file: str
    title: str
    project_code: str | None
    doc_type: str
    acl_group: str


def load_manifest(seed_dir: Path) -> list[ManifestDocument]:
    raw = yaml.safe_load((seed_dir / "manifest.yaml").read_text(encoding="utf-8"))
    return [
        ManifestDocument(
            file=str(entry["file"]),
            title=str(entry["title"]),
            project_code=entry.get("project_code"),
            doc_type=str(entry["doc_type"]),
            acl_group=str(entry["acl_group"]),
        )
        for entry in raw["documents"]
    ]


async def seed_documents(
    session: AsyncSession,
    *,
    seed_dir: Path | None = None,
    only: set[str] | None = None,
    embeddings: Embeddings | None = None,
) -> list[Document]:
    """Ingest every `documents` entry of `SEED_DIR/manifest.yaml` as the admin user.

    Idempotent: ingestion dedupes on the file's sha256, so re-runs return the existing documents
    (a previously `failed` one is retried). `only` restricts to the given file names (tests).
    """
    directory = seed_dir or get_settings().seed_dir
    admin_id = (
        await session.execute(
            select(User.id)
            .where(User.role == "admin", User.external_id.is_(None))
            .order_by(User.username)
            .limit(1)
        )
    ).scalar_one()
    documents: list[Document] = []
    for entry in load_manifest(directory):
        if only is not None and entry.file not in only:
            continue
        path = directory / entry.file
        with path.open("rb") as fh:
            mime = sniff_mime(fh.read(8)) or "application/octet-stream"
        started = time.perf_counter()
        doc = await ingest_document(
            session,
            file_path=path,
            title=entry.title,
            filename=path.name,
            mime=mime,
            project_code=entry.project_code,
            doc_type=entry.doc_type,
            acl_group=entry.acl_group,
            uploaded_by=admin_id,
            embeddings=embeddings,
        )
        print(
            f"  document {entry.file}: {doc.status}, pages={doc.page_count}, ocr={doc.ocr_used}, "
            f"{time.perf_counter() - started:.1f}s" + (f" error={doc.error}" if doc.error else "")
        )
        documents.append(doc)
    return documents


async def seed_meetings(session: AsyncSession, *, seed_dir: Path | None = None) -> list[Meeting]:
    """The sample meeting recordings under `SEED_DIR/meetings`, with minutes.

    Always the mock transcriber and mock model, whatever the providers: the script of the recording is in
    the repo, so seeding stays offline and free. Idempotent on the audio's sha256 per project.
    """
    folder = seed_dir or get_settings().seed_dir
    admin_id = (
        await session.execute(
            select(User.id)
            .where(User.role == "admin", User.external_id.is_(None))
            .order_by(User.username)
            .limit(1)
        )
    ).scalar_one()
    meetings: list[Meeting] = []
    for sample in load_samples(folder):
        path: Path = sample["audio_path"]
        with path.open("rb") as fh:
            mime = sniff_audio(fh.read(12)) or "application/octet-stream"
        meeting, created = await register_meeting(
            session,
            project_code=str(sample["project_code"]),
            title=str(sample["title"]),
            meeting_date=date.fromisoformat(str(sample["meeting_date"])),
            filename=path.name,
            mime=mime,
            sha256=sha256_file(path),
            created_by=admin_id,
        )
        meetings.append(meeting)
        if not created:
            continue
        transcript = await MockTranscriber(folder).transcribe(path, max_seconds=3600)
        lines, truncated = transcript_lines(transcript.segments)
        result = await generate_structured(
            model="main",
            system=SYSTEM,
            user=build_prompt(meeting.title, meeting.meeting_date, lines),
            schema=MinutesDraft,
            context=mock_context(transcript.segments),
            llm=MockStructuredLLM(),
        )
        minutes = assemble_minutes(
            result.value,
            transcript.segments,
            meeting_date=meeting.meeting_date,
            people=await directory(session),
            rfis=await project_rfis(session, meeting.project_code),
            truncated=truncated,
        )
        meeting.transcript = [{"start": s.start, "end": s.end, "text": s.text} for s in transcript.segments]
        meeting.duration_s = transcript.duration_s
        meeting.transcriber = transcript.provider
        meeting.minutes = minutes.model_dump(mode="json")
        meeting.status = "ready"
        await session.commit()
        print(f"  meeting {path.name}: {len(minutes.action_items)} action items")
    return meetings


def unready_message(unready: list[str], rerun: str) -> str:
    """Why a seed that left documents unindexed failed, and what to do."""
    return (
        f"{len(unready)} seed document(s) not indexed ({'; '.join(unready)}): see the errors above (the "
        f"embedder and EMBEDDINGS_PROVIDER, or Tesseract) and run {rerun} again"
    )


async def table_counts(session: AsyncSession) -> dict[str, int]:
    counts: dict[str, int] = {}
    for model in (Department, Employee, User, LeaveBalance, Salary, Project, ProgressItem, Rfi):
        total = (await session.execute(select(func.count()).select_from(model))).scalar_one()
        counts[model.__tablename__] = int(total)
    return counts


async def seed_all(session: AsyncSession, *, documents: bool = True) -> SeedSummary:
    """Seed reference data (committed first), then the seed documents and meeting unless `documents=False`."""
    await seed_reference_data(session)
    await session.commit()
    unready: list[str] = []
    if documents:
        seeded = await seed_documents(session)
        unready = [f"{doc.filename}: {doc.status}" for doc in seeded if doc.status != "ready"]
        await seed_meetings(session)
    return SeedSummary(counts=await table_counts(session), unready=unready)


async def _main() -> None:
    try:
        async with get_sessionmaker()() as session:
            summary = await seed_all(session)
    finally:
        await dispose_engine()
    print("seed complete:", ", ".join(f"{name}={count}" for name, count in summary.counts.items()))
    if summary.unready:
        # Searching and citing would fail much later with a misleading message: fail here, with the cause.
        print(unready_message(summary.unready, "the seed"), file=sys.stderr)
        sys.exit(1)


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
