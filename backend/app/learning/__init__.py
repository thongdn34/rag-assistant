"""Learning loop (SPEC §8): skill/experience retrieval, reflection after runs, feedback → experiences.

Hooks used by the agent and the chat API (called through this module's attributes, so tests can
monkeypatch them):

- `retrieve_context(session, ctx, query)`: approved skills / experiences relevant to the question,
  rendered by the agent as `<skills>` / `<experiences>` blocks (`retrieval.py`).
- `after_run(session_factory, run_id)`: awaited by the agent service after `message.final` (bounded by
  a timeout): skill success bookkeeping, then reflection → `DraftedSkill | None` (`reflection.py`).
- `on_feedback(session_factory, feedback_id, previous_rating=…, previous_comment=…)`: awaited by
  `POST /runs/{id}/feedback`: success counter correction, 👎 + comment → experience draft id
  (`feedback.py`).

Admin review actions live in `review.py`.
"""

from app.learning.feedback import ExperienceDraft, on_feedback
from app.learning.reflection import ReflectionResult, after_run
from app.learning.retrieval import retrieve_context
from app.learning.types import DraftedSkill, RetrievedContext, RetrievedExperience, RetrievedSkill

__all__ = [
    "DraftedSkill",
    "ExperienceDraft",
    "ReflectionResult",
    "RetrievedContext",
    "RetrievedExperience",
    "RetrievedSkill",
    "after_run",
    "on_feedback",
    "retrieve_context",
]
