"""Admin review of learned skills and experiences: edit drafts, approve, reject (SPEC §7).

Every action writes an `admin_action` audit row (`detail` names the action and the item) in the same
transaction. Approval first runs the static checks of `lint.py` (409 with the reasons), and for a skill
also looks at its replay results (`gate.py`). Approving a skill embeds it when needed and records
`approved_by`; approving a version retires its parent. Only drafts are editable; approve needs a draft;
reject takes a draft or an approved item (withdrawing it from retrieval). Edit and approve lock the row, so
what is approved is what was checked.
"""

import difflib
import uuid
from collections.abc import Mapping
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import record
from app.core.errors import Conflict, InvalidInput, NotFound
from app.core.settings import Settings, get_settings
from app.embeddings import Embeddings
from app.learning.gate import check_eval
from app.learning.lint import lint_text, lint_tools
from app.learning.retrieval import embed_passage, experience_text, skill_text
from app.models import Department, Employee, Experience, Skill
from app.policy import TOOLS, UserContext

SKILL_EDITABLE = ("name", "description", "when_to_use", "steps_md", "tools", "department_scope")
EXPERIENCE_EDITABLE = ("trigger", "lesson", "polarity")
REJECTABLE = ("draft", "approved")


def steps_diff(parent: Skill, skill: Skill) -> str:
    """Unified diff of `steps_md`, parent → version."""
    lines = difflib.unified_diff(
        parent.steps_md.splitlines(),
        skill.steps_md.splitlines(),
        fromfile=f"v{parent.version}",
        tofile=f"v{skill.version}",
        lineterm="",
    )
    return "\n".join(lines)


async def _skill(session: AsyncSession, skill_id: uuid.UUID, *, lock: bool = False) -> Skill:
    skill = await session.get(Skill, skill_id, with_for_update={"key_share": True} if lock else None)
    if skill is None:
        raise NotFound("Không tìm thấy kỹ năng.")
    return skill


async def _experience(session: AsyncSession, experience_id: uuid.UUID, *, lock: bool = False) -> Experience:
    experience = await session.get(
        Experience, experience_id, with_for_update={"key_share": True} if lock else None
    )
    if experience is None:
        raise NotFound("Không tìm thấy kinh nghiệm.")
    return experience


async def _directory_names(session: AsyncSession) -> list[str]:
    return list(await session.scalars(select(Employee.full_name)))


def _refuse(problems: list[str]) -> None:
    if problems:
        raise Conflict("Không thể duyệt: " + "; ".join(problems) + ".")


async def _audit(session: AsyncSession, ctx: UserContext, detail: str) -> None:
    await record(session, source="api", ctx=ctx, event="admin_action", detail=detail)


def _text(value: Any, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise InvalidInput(f"Trường “{field}” không được để trống.")
    return text


async def edit_skill(
    session: AsyncSession,
    ctx: UserContext,
    skill_id: uuid.UUID,
    changes: Mapping[str, Any],
    *,
    embeddings: Embeddings | None = None,
) -> Skill:
    skill = await _skill(session, skill_id, lock=True)
    if skill.status != "draft":
        raise Conflict("Chỉ sửa được kỹ năng ở trạng thái nháp.")
    fields = [name for name in SKILL_EDITABLE if name in changes]
    for name in fields:
        value = changes[name]
        if name == "tools":
            tools = [str(tool) for tool in cast(list[Any], value or [])]
            unknown = [tool for tool in tools if tool not in TOOLS]
            if unknown:
                raise InvalidInput(f"Công cụ không hợp lệ: {', '.join(unknown)}")
            skill.tools = list(dict.fromkeys(tools))
        elif name == "department_scope":
            scope = str(value).strip() if value else None
            if (
                scope is not None
                and (await session.scalar(select(Department.id).where(Department.code == scope))) is None
            ):
                raise InvalidInput(f"Phòng ban không tồn tại: {scope}")
            skill.department_scope = scope
        else:
            setattr(skill, name, _text(value, name))
    skill.embedding = await embed_passage(
        skill_text(skill.name, skill.description, skill.when_to_use), embeddings
    )
    await _audit(session, ctx, f"skill.edit id={skill.id} v{skill.version} fields={','.join(fields) or '-'}")
    await session.commit()
    return skill


async def approve_skill(
    session: AsyncSession,
    ctx: UserContext,
    skill_id: uuid.UUID,
    *,
    embeddings: Embeddings | None = None,
    settings: Settings | None = None,
) -> Skill:
    skill = await _skill(session, skill_id, lock=True)
    if skill.status != "draft":
        raise Conflict("Chỉ duyệt được kỹ năng ở trạng thái nháp.")
    fields = {
        "Tên": skill.name,
        "Mô tả": skill.description,
        "Khi nào dùng": skill.when_to_use,
        "Các bước": skill.steps_md,
    }
    names = await _directory_names(session)
    _refuse(lint_text(fields, names) + lint_tools(skill.steps_md, skill.tools or []))
    evaluated = await check_eval(session, skill, settings or get_settings())
    if skill.embedding is None:
        skill.embedding = await embed_passage(
            skill_text(skill.name, skill.description, skill.when_to_use), embeddings
        )
    skill.status = "approved"
    skill.approved_by = ctx.user_id
    detail = f"skill.approve id={skill.id} name={skill.name} v{skill.version} eval={evaluated}"
    if skill.parent_id is not None:
        parent = await session.get(Skill, skill.parent_id)
        if parent is not None and parent.status in ("draft", "approved"):
            parent.status = "retired"
            detail += f"; retired parent id={parent.id} v{parent.version}"
    await _audit(session, ctx, detail)
    await session.commit()
    return skill


async def reject_skill(session: AsyncSession, ctx: UserContext, skill_id: uuid.UUID) -> Skill:
    skill = await _skill(session, skill_id)
    if skill.status not in REJECTABLE:
        raise Conflict("Kỹ năng này không thể từ chối ở trạng thái hiện tại.")
    previous = skill.status
    skill.status = "rejected"
    await _audit(
        session, ctx, f"skill.reject id={skill.id} name={skill.name} v{skill.version} was={previous}"
    )
    await session.commit()
    return skill


async def edit_experience(
    session: AsyncSession,
    ctx: UserContext,
    experience_id: uuid.UUID,
    changes: Mapping[str, Any],
    *,
    embeddings: Embeddings | None = None,
) -> Experience:
    experience = await _experience(session, experience_id, lock=True)
    if experience.status != "draft":
        raise Conflict("Chỉ sửa được kinh nghiệm ở trạng thái nháp.")
    fields = [name for name in EXPERIENCE_EDITABLE if name in changes]
    for name in fields:
        value = changes[name]
        if name == "polarity":
            if value not in ("do", "avoid"):
                raise InvalidInput("polarity phải là “do” hoặc “avoid”.")
            experience.polarity = str(value)
        else:
            setattr(experience, name, _text(value, name))
    experience.embedding = await embed_passage(
        experience_text(experience.trigger, experience.lesson), embeddings
    )
    await _audit(session, ctx, f"experience.edit id={experience.id} fields={','.join(fields) or '-'}")
    await session.commit()
    return experience


async def approve_experience(
    session: AsyncSession,
    ctx: UserContext,
    experience_id: uuid.UUID,
    *,
    embeddings: Embeddings | None = None,
) -> Experience:
    experience = await _experience(session, experience_id, lock=True)
    if experience.status != "draft":
        raise Conflict("Chỉ duyệt được kinh nghiệm ở trạng thái nháp.")
    fields = {"Tình huống": experience.trigger, "Bài học": experience.lesson}
    _refuse(lint_text(fields, await _directory_names(session)))
    if experience.embedding is None:
        experience.embedding = await embed_passage(
            experience_text(experience.trigger, experience.lesson), embeddings
        )
    experience.status = "approved"
    await _audit(session, ctx, f"experience.approve id={experience.id}")
    await session.commit()
    return experience


async def reject_experience(session: AsyncSession, ctx: UserContext, experience_id: uuid.UUID) -> Experience:
    experience = await _experience(session, experience_id)
    if experience.status not in REJECTABLE:
        raise Conflict("Kinh nghiệm này không thể từ chối ở trạng thái hiện tại.")
    previous = experience.status
    experience.status = "rejected"
    await _audit(session, ctx, f"experience.reject id={experience.id} was={previous}")
    await session.commit()
    return experience
