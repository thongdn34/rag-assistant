"""Values the learning loop hands to the agent (no DB or LLM imports: `app.agent.prompts` uses them)."""

import uuid
from dataclasses import dataclass, field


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


@dataclass(frozen=True, slots=True)
class DraftedSkill:
    """A skill draft created by reflection (announced as `learning.proposed`)."""

    id: uuid.UUID
    name: str
    version: int
    parent_id: uuid.UUID | None = None
