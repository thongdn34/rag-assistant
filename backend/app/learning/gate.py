"""What, besides the lint, stands between a skill draft and its approval: recorded replay results.

`scripts/eval_skill.py` replays the critical cases with one skill forced into the prompt and stores the
outcome with the hash of the content and the model. At approval (SPEC §12):

- a failed result for this exact content on the current model always blocks;
- with `SKILL_EVAL_REQUIRED=true` a passed result for this content and model is also needed.

Only results of the real model count. The scripted mock reacts to hardly anything a skill says, so its
results prove only that the replay runs; with `LLM_PROVIDER=mock` nothing counts.
"""

import hashlib
import json
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict
from app.core.settings import Settings
from app.models import Skill, SkillEval

EVAL_FAILED = (
    "Không thể duyệt: kỹ năng không đạt lần chạy thử với đúng nội dung và mô hình hiện tại. "
    "Hãy sửa kỹ năng rồi chạy thử lại."
)
EVAL_REQUIRED = (
    "Không thể duyệt: hệ thống yêu cầu kỹ năng đạt chạy thử trước khi duyệt, nhưng chưa có kết quả đạt "
    "cho nội dung và mô hình hiện tại."
)


def content_sha256(skill: Skill) -> str:
    """Of everything about a skill that reaches a model or decides who gets it."""
    content = [
        skill.name,
        skill.description,
        skill.when_to_use,
        skill.steps_md,
        list(skill.tools or []),
        skill.department_scope,
    ]
    return hashlib.sha256(json.dumps(content, ensure_ascii=False).encode("utf-8")).hexdigest()


async def check_eval(session: AsyncSession, skill: Skill, settings: Settings) -> Literal["passed", "none"]:
    """Raise `Conflict` when the recorded results forbid approving `skill`; else say what they are."""
    results: list[bool] = []
    if settings.llm_provider == "anthropic":
        found = await session.scalars(
            select(SkillEval.passed).where(
                SkillEval.skill_id == skill.id,
                SkillEval.content_sha256 == content_sha256(skill),
                SkillEval.model == settings.llm_model,
            )
        )
        results = list(found)
    if False in results:
        raise Conflict(EVAL_FAILED)
    if results:
        return "passed"
    if settings.skill_eval_required:
        raise Conflict(EVAL_REQUIRED)
    return "none"
