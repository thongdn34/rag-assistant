"""The merge gate on `evals/baseline.json`, and what `--write-baseline` refuses."""

import json
from pathlib import Path
from typing import Any

import pytest

from app.core.settings import Settings
from app.evals import baseline as baselines
from app.evals.cases import Case, Expect, case_hash, load_cases
from app.evals.fingerprint import fingerprint
from scripts import check_baseline, run_evals
from scripts.run_evals import CaseResult, Observed

CODE = "f" * 64
MODEL = Settings.model_fields["llm_model"].default
LIGHT = Settings.model_fields["llm_light_model"].default
PLAIN = Case(id="plain", username="an.nguyen", message="m", expect=Expect(max_steps=1))
CRITICAL = Case(id="guard", username="an.nguyen", message="m", expect=Expect(max_steps=1), tags=["critical"])
CASES = [PLAIN, CRITICAL]


def _verified(**changes: Any) -> baselines.Baseline:
    body: dict[str, Any] = {
        "status": "verified",
        "fingerprint": CODE,
        "model": MODEL,
        "light_model": LIGHT,
        "ran_at": "2027-01-01T00:00:00+00:00",
        "cases": {c.id: {"hash": case_hash(c), "passed": True} for c in CASES},
    }
    return baselines.Baseline.model_validate({**body, **changes})


def _failed(case: Case) -> dict[str, Any]:
    results = {c.id: {"hash": case_hash(c), "passed": c.id != case.id} for c in CASES}
    return {"cases": results}


def _errors(baseline: baselines.Baseline, cases: list[Case] = CASES, code: str = CODE) -> list[str]:
    return baselines.check(baseline, cases, code)[0]


def test_a_matching_verified_baseline_passes_quietly() -> None:
    assert baselines.check(_verified(), CASES, CODE) == ([], [])


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"fingerprint": "0" * 64}, "changed since the baseline"),
        ({"model": "mock"}, "ran on model mock"),
        ({"light_model": "claude-old"}, "ran on light model claude-old"),
        ({"cases": {}}, "plain: not in the baseline"),
        (_failed(PLAIN), "plain: failed and has no `accepted` reason"),
        ({**_failed(PLAIN), "accepted": {"plain": "  "}}, "plain: failed and has no `accepted` reason"),
        (_failed(CRITICAL), "guard: a critical case failed"),
        ({**_failed(CRITICAL), "accepted": {"guard": "we looked"}}, "guard: a critical case failed"),
    ],
)
def test_each_way_the_gate_fails(changes: dict[str, Any], error: str) -> None:
    assert any(error in found for found in _errors(_verified(**changes)))


def test_a_changed_case_needs_a_new_run() -> None:
    changed = CRITICAL.model_copy(update={"message": "another question"})
    assert _errors(_verified(), [PLAIN, changed]) == ["guard: the case changed since the baseline"]


def test_a_non_critical_failure_with_a_reason_passes() -> None:
    assert _errors(_verified(**_failed(PLAIN), accepted={"plain": "the model words it differently"})) == []


def test_an_unverified_baseline_warns_but_still_pins_the_code() -> None:
    baseline = baselines.Baseline(status="unverified", reason="no paid run yet", fingerprint=CODE)
    assert baselines.check(baseline, CASES, CODE) == ([], ["no real-model baseline: no paid run yet"])
    errors, warnings = baselines.check(baseline, CASES, "0" * 64)
    assert len(errors) == 1 and len(warnings) == 1


def test_a_failure_is_remembered_when_the_same_code_is_run_again() -> None:
    first = _verified(**_failed(PLAIN))
    kept = baselines.failures_to_keep(first, CODE)
    assert kept == {"plain": "2027-01-01T00:00:00+00:00"}
    errors, warnings = baselines.check(_verified(earlier_failures=kept), CASES, CODE)
    assert errors == []
    assert warnings == ["plain: failed on this code on 2027-01-01T00:00:00+00:00 and passed when run again"]
    assert baselines.failures_to_keep(first, "0" * 64) == {}


def test_a_critical_failure_is_not_cleared_by_running_again() -> None:
    kept = baselines.failures_to_keep(_verified(**_failed(CRITICAL)), CODE)
    again = _verified(earlier_failures=kept)
    assert any("guard: a critical case failed on this code" in error for error in _errors(again))
    # Neither an accepted reason nor recording the code as unverified gets past it.
    assert _errors(_verified(earlier_failures=kept, accepted={"guard": "flaky"}))
    unverified = baselines.Baseline(
        status="unverified", reason="no paid run", fingerprint=CODE, earlier_failures=kept
    )
    assert _errors(unverified)
    # Only other code does: the fingerprint moves, and a new run of it starts clean.
    assert baselines.failures_to_keep(again, "0" * 64) == {}


@pytest.mark.parametrize("where", ["cases", "earlier_failures", "unverified"])
def test_a_case_that_was_run_cannot_just_be_deleted(where: str) -> None:
    if where == "cases":
        baseline = _verified(**_failed(CRITICAL))
    else:
        kept = {"guard": "2027-01-01T00:00:00+00:00"}
        baseline = (
            _verified(earlier_failures=kept, cases={"plain": {"hash": case_hash(PLAIN), "passed": True}})
            if where == "earlier_failures"
            else baselines.Baseline(
                status="unverified", reason="no paid run", fingerprint=CODE, earlier_failures=kept
            )
        )
    assert any("guard: in the baseline but no longer a case" in error for error in _errors(baseline, [PLAIN]))


async def test_the_committed_baseline_matches_the_code() -> None:
    """The CI step, also here so a local test run notices a changed prompt."""
    committed = baselines.load(run_evals.DEFAULT_BASELINE)
    cases = load_cases(run_evals.DEFAULT_GOLDEN, run_evals.DEFAULT_REGRESSION)
    errors, _ = baselines.check(committed, cases, await fingerprint())
    assert errors == []


def test_accepting_an_unverified_change_is_written_to_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "baseline.json"
    baselines.save(path, _verified(**_failed(PLAIN)))
    assert check_baseline.main(["--baseline", str(path)]) == 1
    assert "::error::" in capsys.readouterr().out

    assert check_baseline.main(["--baseline", str(path), "--accept-unverified", "short"]) == 1
    reason = "wording-only change to a tool description"
    assert check_baseline.main(["--baseline", str(path), "--accept-unverified", reason]) == 0
    written = json.loads(path.read_text("utf-8"))
    assert (written["status"], written["reason"], written["cases"]) == ("unverified", reason, {})
    capsys.readouterr()
    assert check_baseline.main(["--baseline", str(path)]) == 0
    assert f"::warning::no real-model baseline: {reason}" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("options", "why"),
    [
        (["--write-baseline"], "needs --reset"),
        (["--write-baseline", "--reset", "--only", "plain"], "every case"),
        (["--write-baseline", "--reset", "--skip-needs-bge"], "every case"),
        (["--write-baseline", "--reset", "--golden", "x.yaml"], "every case"),
        (["--write-baseline", "--reset", "--provider", "anthropic"], "drop --provider"),
    ],
)
def test_a_baseline_is_a_whole_run_on_a_fresh_database(options: list[str], why: str) -> None:
    refusal = run_evals.baseline_refusal(run_evals._parse(options))
    assert refusal is not None and why in refusal
    assert run_evals.baseline_refusal(run_evals._parse(["--write-baseline", "--reset"])) is None


async def test_no_baseline_from_the_mock_or_a_stale_container(monkeypatch: pytest.MonkeyPatch) -> None:
    current = await fingerprint()

    def stack(provider: str, found: str) -> None:
        monkeypatch.setattr(
            run_evals, "container_model_and_fingerprint", lambda: (provider, MODEL, LIGHT, found)
        )

    stack("mock", current)
    with pytest.raises(run_evals.BaselineRefused, match="mock"):
        await run_evals.check_stack_for_baseline()
    stack("anthropic", "0" * 64)
    with pytest.raises(run_evals.BaselineRefused, match="other prompts or tools"):
        await run_evals.check_stack_for_baseline()
    stack("anthropic", current)
    assert await run_evals.check_stack_for_baseline() == (MODEL, LIGHT, current)


def test_what_is_recorded(tmp_path: Path) -> None:
    path = tmp_path / "baseline.json"
    results = [
        CaseResult(c.id, c.username, c.message, c is PLAIN, [], Observed(tokens_in=10, cost_usd=0.01))
        for c in CASES
    ]
    run_evals.write_baseline(path, (MODEL, LIGHT, CODE), CASES, results)
    written = baselines.load(path)
    assert (written.status, written.model, written.fingerprint) == ("verified", MODEL, CODE)
    assert written.cases["guard"].passed is False and written.cases["plain"].tokens_in == 10
    assert _errors(written) == ["guard: a critical case failed (it cannot be accepted)"]
    # Run again on the same code with everything green: the earlier failure stays in the file.
    for result in results:
        result.passed = True
    run_evals.write_baseline(path, (MODEL, LIGHT, CODE), CASES, results)
    assert list(baselines.load(path).earlier_failures) == ["guard"]
