"""Approved skills and experiences relevant to a question (SPEC §8 `load_context`).

The question is embedded as a `query`; skills (embedded on name + description + when_to_use) and
experiences (trigger + lesson) are stored as `passage` vectors. Top 3 of each with cosine similarity
≥ `SKILL_MIN_SIMILARITY`; skills are limited to the user's department or unscoped ones. Retrieved skills
get `usage_count + 1` in the caller's transaction (the graph commits it with `runs.skills_used`).
"""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnElement, Float, literal, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.settings import get_settings
from app.embeddings import Embeddings, EmbeddingsError, get_embeddings
from app.learning.types import RetrievedContext, RetrievedExperience, RetrievedSkill
from app.models import Experience, Skill
from app.models._types import embedding_type
from app.policy import UserContext

log = get_logger(__name__)

SKILL_TOP_K = 3
EXPERIENCE_TOP_K = 3


def skill_text(name: str, description: str, when_to_use: str) -> str:
    """The text a skill is embedded on (retrieval and version matching)."""
    return "\n".join(part.strip() for part in (name, description, when_to_use) if part.strip())


def experience_text(trigger: str, lesson: str) -> str:
    return "\n".join(part.strip() for part in (trigger, lesson) if part.strip())


async def embed_passage(text: str, embeddings: Embeddings | None = None) -> list[float]:
    [vector] = await (embeddings or get_embeddings()).embed([text], "passage")
    return vector


def cosine_distance(column: Any, vector: Sequence[float]) -> ColumnElement[float]:
    """`column <=> vector` (pgvector cosine distance = 1 − cosine similarity)."""
    return column.op("<=>", return_type=Float())(literal(list(vector), embedding_type()))


async def retrieve_context(
    session: AsyncSession,
    ctx: UserContext,
    query: str,
    *,
    embeddings: Embeddings | None = None,
    min_similarity: float | None = None,
) -> RetrievedContext:
    threshold = get_settings().skill_min_similarity if min_similarity is None else min_similarity
    try:
        [qvec] = await (embeddings or get_embeddings()).embed([query], "query")
    except EmbeddingsError as exc:
        # Learning context is an optimization: the run continues without it.
        log.warning("learning_retrieval_unavailable", error=str(exc))
        return RetrievedContext()
    max_distance = 1.0 - threshold

    skill_distance = cosine_distance(Skill.embedding, qvec)
    skill_rows = await session.execute(
        select(Skill)
        .where(
            Skill.status == "approved",
            Skill.embedding.is_not(None),
            or_(Skill.department_scope.is_(None), Skill.department_scope == ctx.department_code),
            skill_distance <= max_distance,
        )
        .order_by(skill_distance)
        .limit(SKILL_TOP_K)
    )
    skills = [
        RetrievedSkill(
            id=row.id,
            name=row.name,
            description=row.description,
            when_to_use=row.when_to_use,
            steps_md=row.steps_md,
            tools=tuple(row.tools or ()),
        )
        for row in skill_rows.scalars()
    ]

    exp_distance = cosine_distance(Experience.embedding, qvec)
    exp_rows = await session.execute(
        select(Experience)
        .where(
            Experience.status == "approved",
            Experience.embedding.is_not(None),
            exp_distance <= max_distance,
        )
        .order_by(exp_distance)
        .limit(EXPERIENCE_TOP_K)
    )
    experiences = [
        RetrievedExperience(id=row.id, trigger=row.trigger, lesson=row.lesson, polarity=row.polarity)
        for row in exp_rows.scalars()
    ]

    if skills:
        await session.execute(
            update(Skill)
            .where(Skill.id.in_([skill.id for skill in skills]))
            .values(usage_count=Skill.usage_count + 1)
        )
    log.info("learning_context", skills=len(skills), experiences=len(experiences))
    return RetrievedContext(skills=skills, experiences=experiences)
