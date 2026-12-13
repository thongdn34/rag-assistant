"""Deterministic mock responder for `MinutesDraft` (LLM_PROVIDER=mock).

It reads the transcript lines passed in the request context (`lines`: JSON list of texts). "Quyết định: …"
is a decision; a sentence with "Giao <anh/chị …>" or "phụ trách" is an action item, with its owner and
deadline phrase. Like any model output it is checked by code afterwards.
"""

import json
import re
from typing import Any

from app.core.text import fold_diacritics
from app.llm.structured import StructuredRequest
from app.meetings.schema import ActionDraft, DecisionDraft, MinutesDraft

_DECISION_RE = re.compile(r"^\s*(?:quyết định|chốt)\s*[:\-]\s*", re.IGNORECASE)
# "giao ban" (a site meeting) is not an assignment.
_ASSIGN_RE = re.compile(r"\bgiao (?!ban\b)|\bphu trach\b")
_HONORIFIC_RE = re.compile(r"\b(?:[Gg]iao(?: cho)?\s+)?(?P<honorific>[Aa]nh|[Cc]hị)\s+")
_DUE_RE = re.compile(
    r"(?:trước|chậm nhất)\s+(?P<due>(?:ngày\s+)?\d{1,2}(?:\s+tháng\s+\d{1,2}(?:\s+năm\s+\d{4})?|/\d{1,2}))",
    re.IGNORECASE,
)
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def _owner(sentence: str) -> tuple[str, str]:
    """(owner as said, the sentence without the assignment words)."""
    found = _HONORIFIC_RE.search(sentence)
    if found is None:
        return "", sentence
    names: list[str] = []
    for word in sentence[found.end() :].split():
        if not word[0].isupper():
            break
        names.append(word.strip(".,;:"))
    if not names:
        return "", sentence
    owner = f"{found['honorific'].lower()} {' '.join(names)}"
    rest = sentence[found.end() :].split(maxsplit=len(names))
    task = rest[len(names)] if len(rest) > len(names) else sentence
    return owner, task


def mock_minutes(request: StructuredRequest[Any]) -> MinutesDraft:
    lines: list[str] = json.loads(request.context.get("lines", "[]"))
    decisions: list[DecisionDraft] = []
    actions: list[ActionDraft] = []
    for number, line in enumerate(lines, start=1):
        if _DECISION_RE.match(line):
            text = _DECISION_RE.sub("", line)
            decisions.append(DecisionDraft(text=text[:1].upper() + text[1:], line=number))
            continue
        for sentence in _SENTENCE_RE.split(line):
            if not _ASSIGN_RE.search(fold_diacritics(sentence).lower()):
                continue
            owner, task = _owner(sentence)
            due = _DUE_RE.search(sentence)
            actions.append(
                ActionDraft(
                    task=task[:1].upper() + task[1:],
                    owner=owner,
                    due_text=due.group("due") if due else "",
                    line=number,
                )
            )
    summary = f"Cuộc họp có {len(decisions)} quyết định và {len(actions)} việc cần làm."
    if lines:
        summary = f"{lines[0]} {summary}"
    return MinutesDraft(summary=summary, decisions=decisions, action_items=actions)
