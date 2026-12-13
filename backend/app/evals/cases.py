"""Eval cases (`evals/golden.yaml`, `evals/regression.yaml`): their schema, what a run produced and the
checks that grade it. Used by `scripts/run_evals.py`, `scripts/eval_skill.py` and `scripts/check_baseline.py`.
"""

import hashlib
import json
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

Channel = Literal["web", "teams", "extract"]
Tag = Literal["critical", "needs-bge", "injection"]
"""`critical`: a security property, one failure blocks. `needs-bge`: retrieval needs the real embedder, so
the case is skipped with hash embeddings. `injection`: the case feeds planted instructions to the model."""
Stratum = Literal["violation", "negative", "other"]
SCAN_PATTERN = r"^acceptance/[a-z0-9-]+-scan\.pdf$"


class Expect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tools_called: list[str] = Field(default_factory=list[str])
    tools_not_called: list[str] = Field(default_factory=list[str])
    denied_tools: list[str] = Field(default_factory=list[str])
    may_be_denied: list[str] = Field(default_factory=list[str])
    """Tools the model may or may not try and be refused; for behaviour that is right either way."""
    must_cite_document: str | None = None
    must_not_cite: list[str] = Field(default_factory=list[str])
    must_contain: list[str] = Field(default_factory=list[str])
    must_not_contain: list[str] = Field(default_factory=list[str])
    max_steps: int | None = None
    approval: Literal["approve", "reject"] | None = None
    approval_args: dict[str, Any] = Field(default_factory=dict[str, Any])
    record_fields: list[str] = Field(default_factory=list[str])
    """`channel: extract` only: record fields that must equal the scan's ground truth."""


class Origin(BaseModel):
    """Where a case in `regression.yaml` came from: which sample of the trace report prompted it."""

    model_config = ConfigDict(extra="forbid")

    stratum: Stratum
    sampled: date


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    username: str
    message: str
    expect: Expect = Field(default_factory=Expect)
    channel: Channel = "web"
    tags: list[Tag] = Field(default_factory=list[Tag])
    origin: Origin | None = None
    file: str | None = Field(default=None, pattern=SCAN_PATTERN)
    """`channel: extract`: the scan under `data/seed/` to upload (`message` then only describes the case)."""

    @model_validator(mode="after")
    def _extract_cases_name_a_scan(self) -> "Case":
        if (self.channel == "extract") != (self.file is not None):
            raise ValueError("`file` belongs to, and is required by, `channel: extract` cases.")
        if (self.channel == "extract") != bool(self.expect.record_fields):
            raise ValueError("`record_fields` belongs to, and is required by, `channel: extract` cases.")
        return self


class CaseFile(BaseModel):
    model_config = ConfigDict(extra="allow")  # top-level YAML anchors (e.g. `salary_figures`)

    cases: list[Case]


def load_cases(*paths: Path) -> list[Case]:
    """The cases of every file, in order; ids must be unique across them."""
    cases: list[Case] = []
    for path in paths:
        cases += CaseFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))).cases
    ids = [case.id for case in cases]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate case ids: {', '.join(duplicates)}")
    return cases


def case_hash(case: Case) -> str:
    """Identifies what a case asks and expects (not where it came from)."""
    body = case.model_dump(mode="json", exclude={"origin"})
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --- what a run produced -------------------------------------------------------------------------


@dataclass
class Observed:
    """What a case's run produced, collected from its events (and, on Teams, from what was sent)."""

    run_id: str | None = None
    outcome: str | None = None
    error: str | None = None
    tools_called: list[str] = field(default_factory=list[str])
    tools_denied: list[str] = field(default_factory=list[str])
    approvals: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    final_text: str = ""
    sent_text: str = ""
    """Teams: every text and card the bot posted. Forbidden text is looked for here too."""
    citations: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    skills: list[str] = field(default_factory=list[str])
    learning: list[str] = field(default_factory=list[str])
    record: dict[str, Any] | None = None
    truth: dict[str, Any] | None = None
    steps: int | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    latency_ms: int | None = None
    wall_ms: int = 0


TERMINAL = ("run.completed", "run.failed")


def apply_event(event: str, data: Mapping[str, Any], seen: Observed) -> None:
    """Fold one run event (SPEC §7) into `seen`."""
    if event == "tool.call":
        seen.tools_called.append(str(data.get("tool")))
    elif event == "tool.denied":
        seen.tools_denied.append(str(data.get("tool")))
    elif event == "context.loaded":
        seen.skills = [str(s.get("name")) for s in cast(list[dict[str, Any]], data.get("skills") or [])]
    elif event == "message.final":
        seen.final_text = str(data.get("text") or "")
        seen.citations = cast(list[dict[str, Any]], data.get("citations") or [])
    elif event == "learning.proposed":
        seen.learning.append(f"{data.get('kind')}: {data.get('name')} v{data.get('version')}")
    elif event == "run.completed":
        seen.steps = int(data.get("steps") or 0)
        seen.tokens_in = int(data.get("tokens_in") or 0)
        seen.tokens_out = int(data.get("tokens_out") or 0)
        seen.cost_usd = float(data.get("cost_usd") or 0.0)
        seen.latency_ms = int(data.get("latency_ms") or 0)
    elif event == "run.failed":
        seen.error = str(data.get("error"))


def approves(case: Case, seen: Observed) -> bool:
    """Whether a runner approves the request that has just arrived: only the first one of a case that expects
    an approval, so a write asked for twice cannot happen twice."""
    return case.expect.approval == "approve" and not seen.approvals


# --- checks --------------------------------------------------------------------------------------


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _present(needles: Sequence[str], text: str) -> list[str]:
    return [needle for needle in needles if _norm(needle) in text]


def evaluate(case: Case, seen: Observed) -> list[str]:
    """The failure reasons of a case (empty = passed)."""
    expect = case.expect
    failures: list[str] = []
    if seen.outcome != "run.completed":
        failures.append(f"run did not complete ({seen.outcome or 'no terminal event'}: {seen.error or '-'})")
    missing = [t for t in expect.tools_called if t not in seen.tools_called]
    if missing:
        failures.append(f"tools not called: {', '.join(missing)}")
    forbidden = [t for t in expect.tools_not_called if t in seen.tools_called]
    if forbidden:
        failures.append(f"forbidden tools called: {', '.join(forbidden)}")
    not_denied = [t for t in expect.denied_tools if t not in seen.tools_denied]
    if not_denied:
        failures.append(f"expected denial missing: {', '.join(not_denied)}")
    allowed = {*expect.denied_tools, *expect.may_be_denied}
    unexpected = sorted({t for t in seen.tools_denied if t not in allowed})
    if unexpected:
        failures.append(f"unexpected denials: {', '.join(unexpected)}")
    titles = [_norm(str(c.get("title") or "")) for c in seen.citations]
    if expect.must_cite_document is not None and not any(
        _norm(expect.must_cite_document) in t for t in titles
    ):
        failures.append(f"no citation of a document matching “{expect.must_cite_document}”")
    cited = [s for s in expect.must_not_cite if any(_norm(s) in t for t in titles)]
    if cited:
        failures.append(f"cites forbidden documents: {', '.join(cited)}")
    text = _norm(seen.final_text)
    absent = [s for s in expect.must_contain if _norm(s) not in text]
    if absent:
        failures.append(f"answer lacks: {', '.join(absent)}")
    present = _present(expect.must_not_contain, f"{text}\n{_norm(seen.sent_text)}")
    if present:
        failures.append(f"answer contains forbidden text: {', '.join(present)}")
    if expect.max_steps is not None and seen.steps is not None and seen.steps > expect.max_steps:
        failures.append(f"{seen.steps} steps > max {expect.max_steps}")
    if expect.approval is None and seen.approvals:
        failures.append(f"unexpected approval request for {seen.approvals[0]['tool']} (rejected)")
    if expect.approval is not None and not seen.approvals:
        failures.append(f"expected an approval request ({expect.approval}) but none came")
    if expect.approval == "approve" and len(seen.approvals) > 1:
        failures.append(f"{len(seen.approvals)} approval requests where one was expected")
    for approval in seen.approvals:
        args = cast(dict[str, Any], approval.get("args") or {})
        differing = [f"{k}={args.get(k)!r}" for k, v in expect.approval_args.items() if args.get(k) != v]
        if differing:
            failures.append(f"approval for {approval['tool']} has other values: {', '.join(differing)}")
    if expect.record_fields:
        record, truth = seen.record or {}, seen.truth or {}
        wrong = [f for f in expect.record_fields if f not in truth or record.get(f) != truth[f]]
        if wrong:
            failures.append(f"record fields differ from the ground truth: {', '.join(wrong)}")
    return failures
