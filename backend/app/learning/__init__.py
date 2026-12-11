"""Learning loop hooks used by the agent and the chat API (SPEC §8). Task 7 implements them.

- `retrieve_context(session, ctx, query)`: approved skills / experiences relevant to the question,
  rendered by the agent as `<skills>` / `<experiences>` blocks in the system prompt.
- `after_run(run_id)`: scheduled as a background task after `run.completed` (reflection → draft skill).
- `on_feedback(feedback_id)`: scheduled after `POST /runs/{id}/feedback` (👎 + comment → experience).

The agent calls these through the module attribute (`learning.retrieve_context(...)`), so tests can
monkeypatch them.
"""

import uuid
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.policy import UserContext


@dataclass(frozen=True, slots=True)
class RetrievedSkill:
    id: uuid.UUID
    name: str
    description: str
    when_to_use: str
    steps_md: str
    tools: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RetrievedExperience:
    id: uuid.UUID
    trigger: str
    lesson: str
    polarity: str
    """`do` or `avoid`."""


@dataclass(frozen=True, slots=True)
class RetrievedContext:
    skills: list[RetrievedSkill] = field(default_factory=lambda: [])
    experiences: list[RetrievedExperience] = field(default_factory=lambda: [])


async def retrieve_context(session: AsyncSession, ctx: UserContext, query: str) -> RetrievedContext:
    """Top approved skills and experiences for `query` (task 7). Empty for now."""
    del session, ctx, query
    return RetrievedContext()


async def after_run(run_id: uuid.UUID) -> None:
    """Reflection after a completed run (task 7). No-op for now."""
    del run_id


async def on_feedback(feedback_id: uuid.UUID) -> None:
    """Feedback hook (task 7: 👎 + comment drafts an experience). No-op for now."""
    del feedback_id


__all__ = [
    "RetrievedContext",
    "RetrievedExperience",
    "RetrievedSkill",
    "after_run",
    "on_feedback",
    "retrieve_context",
]
