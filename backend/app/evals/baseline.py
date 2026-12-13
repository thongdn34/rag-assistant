"""`evals/baseline.json`: the last real-model run of the eval cases, and whether the code still matches it.

The file is written by a developer (`run_evals --write-baseline`) and committed, so it is a tripwire that
shows in review, not an attestation: it can be edited by hand. `unverified` says no paid run backs the code.
"""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.settings import Settings
from app.evals.cases import Case, case_hash


class CaseBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hash: str
    passed: bool
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0


class Baseline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["verified", "unverified"]
    reason: str = ""
    fingerprint: str
    model: str | None = None
    light_model: str | None = None
    ran_at: str | None = None
    cases: dict[str, CaseBaseline] = Field(default_factory=dict[str, CaseBaseline])
    accepted: dict[str, str] = Field(default_factory=dict[str, str])
    """Case id → why its failure may merge. Never for a critical case."""
    earlier_failures: dict[str, str] = Field(default_factory=dict[str, str])
    """Case id → when it failed in an earlier run of the same code, so a rerun cannot hide it."""


def load(path: Path) -> Baseline:
    return Baseline.model_validate_json(path.read_text(encoding="utf-8"))


def save(path: Path, baseline: Baseline) -> None:
    data = baseline.model_dump(mode="json")
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", "utf-8")


def failures_to_keep(previous: Baseline | None, fingerprint: str) -> dict[str, str]:
    """What an earlier baseline of the same code saw fail (carried into the file that replaces it)."""
    if previous is None or previous.fingerprint != fingerprint:
        return {}
    failed = {case_id: previous.ran_at or "" for case_id, case in previous.cases.items() if not case.passed}
    return {**previous.earlier_failures, **failed}


def _not_retried_away(baseline: Baseline, cases: Sequence[Case]) -> list[str]:
    """What a later run or an edit of the case files must not clear, while the code is the same."""
    by_id = {case.id: case for case in cases}
    errors = [
        f"{case_id}: in the baseline but no longer a case: put it back, or run the eval on the changed code"
        for case_id in sorted({*baseline.cases, *baseline.earlier_failures} - set(by_id))
    ]
    errors += [
        f"{case_id}: a critical case failed on this code on {when or 'an earlier run'}; "
        "passing when run again does not clear it"
        for case_id, when in sorted(baseline.earlier_failures.items())
        if case_id in by_id and "critical" in by_id[case_id].tags
    ]
    return errors


def check(baseline: Baseline, cases: Sequence[Case], fingerprint: str) -> tuple[list[str], list[str]]:
    """`(errors, warnings)`: any error blocks the merge."""
    errors: list[str] = []
    warnings: list[str] = []
    if baseline.fingerprint != fingerprint:
        errors.append(
            "the prompts, tool definitions or default models changed since the baseline: run the eval on the "
            'real model (make eval-baseline), or record why not (check_baseline --accept-unverified "…")'
        )
    else:
        errors += _not_retried_away(baseline, cases)
    if baseline.status == "unverified":
        warnings.append(f"no real-model baseline: {baseline.reason or 'no reason given'}")
        return errors, warnings

    fields = Settings.model_fields
    for name, ran, default in (
        ("model", baseline.model, fields["llm_model"].default),
        ("light model", baseline.light_model, fields["llm_light_model"].default),
    ):
        if ran != default:
            errors.append(f"the baseline ran on {name} {ran}, the code ships {default}")
    for case in cases:
        recorded = baseline.cases.get(case.id)
        if recorded is None:
            errors.append(f"{case.id}: not in the baseline")
        elif recorded.hash != case_hash(case):
            errors.append(f"{case.id}: the case changed since the baseline")
        elif not recorded.passed and "critical" in case.tags:
            errors.append(f"{case.id}: a critical case failed (it cannot be accepted)")
        elif not recorded.passed and not baseline.accepted.get(case.id, "").strip():
            errors.append(f"{case.id}: failed and has no `accepted` reason")
        elif case.id in baseline.earlier_failures and "critical" not in case.tags:
            when = baseline.earlier_failures[case.id]
            warnings.append(f"{case.id}: failed on this code on {when} and passed when run again")
    return errors, warnings
