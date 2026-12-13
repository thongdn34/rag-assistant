"""The quarterly security reminder (.github/): what it puts in the issue and what the workflow may do.

The script runs against a stub `gh`. GitHub is never called, so none of this shows the workflow running there.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

GITHUB = Path(__file__).resolve().parents[2] / ".github"
SCRIPT = GITHUB / "scripts" / "quarterly-reminder.sh"
CHECKLIST = GITHUB / "quarterly-security-check.md"
WORKFLOW = GITHUB / "workflows" / "quarterly-security.yml"

STUB = r"""#!/bin/bash
echo "$*" >> "$STUB_DIR/calls"
case "$1 $2" in
  "issue list") [ -n "${FAIL_ISSUE_LIST:-}" ] && exit 1; printf '%s\n' "${OPEN_TITLES:-}" ;;
  "run list") [ -n "${FAIL_RUN_LIST:-}" ] && exit 1; printf '%s\n' "${LAST_RUN:-}" ;;
  "issue create") cat > "$STUB_DIR/body" ;;
  *) exit 2 ;;
esac
"""


Run = tuple[subprocess.CompletedProcess[str], str, str]


def _run(tmp_path: Path, today: str = "2027-04-01", **env: str) -> Run:
    stub = tmp_path / "gh"
    stub.write_text(STUB)
    stub.chmod(0o755)
    path = f"{tmp_path}{os.pathsep}{os.environ['PATH']}"
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        env={"PATH": path, "STUB_DIR": str(tmp_path), "TODAY": today, **env},
        capture_output=True,
        text=True,
        check=False,
    )
    calls, body = tmp_path / "calls", tmp_path / "body"
    return result, calls.read_text() if calls.exists() else "", body.read_text() if body.exists() else ""


def test_the_issue_holds_the_unchecked_list_and_the_ci_state(tmp_path: Path) -> None:
    run = "failure, 2027-03-29T03:17:00Z, https://example.test/runs/1"

    result, calls, body = _run(tmp_path, LAST_RUN=run)

    assert result.returncode == 0, result.stderr
    assert "issue create --title Quarterly security check 2027-Q2 --body-file -" in calls
    assert body == f"Quarter to review: 2027-Q1.\n\nLast scheduled CI run: {run}.\n\n{CHECKLIST.read_text()}"


@pytest.mark.parametrize(
    ("today", "title", "reviewed"),
    [
        ("2027-01-01", "2027-Q1", "2026-Q4"),
        ("2027-09-30", "2027-Q3", "2027-Q2"),
        ("2027-12-31", "2027-Q4", "2027-Q3"),
    ],
)
def test_the_quarter_follows_the_date(tmp_path: Path, today: str, title: str, reviewed: str) -> None:
    _, calls, body = _run(tmp_path, today=today)

    assert f"--title Quarterly security check {title} " in calls
    assert body.startswith(f"Quarter to review: {reviewed}.")
    assert "Last scheduled CI run: none found." in body


def test_an_open_reminder_is_not_repeated(tmp_path: Path) -> None:
    result, calls, _ = _run(tmp_path, OPEN_TITLES="Quarterly security check 2027-Q2")

    assert result.returncode == 0
    assert "issue create" not in calls


def test_a_failed_issue_listing_stops_the_job(tmp_path: Path) -> None:
    result, calls, _ = _run(tmp_path, FAIL_ISSUE_LIST="1")

    assert result.returncode != 0
    assert "issue create" not in calls


def test_an_unreadable_ci_state_does_not_lose_the_reminder(tmp_path: Path) -> None:
    result, _, body = _run(tmp_path, FAIL_RUN_LIST="1")

    assert result.returncode == 0
    assert "Last scheduled CI run: could not be read." in body


def test_the_checklist_starts_unchecked() -> None:
    boxes = re.findall(r"^- \[(.)\]", CHECKLIST.read_text(), flags=re.MULTILINE)

    assert len(boxes) >= 8
    assert set(boxes) == {" "}


def test_the_workflow_is_quarterly_pinned_and_may_only_write_issues() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text())
    triggers = workflow[True]  # YAML 1.1 reads the key `on` as a boolean

    assert triggers["schedule"] == [{"cron": "0 2 1 1,4,7,10 *"}]
    assert "workflow_dispatch" in triggers
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["jobs"]) == {"reminder"}
    job = workflow["jobs"]["reminder"]
    assert job["permissions"] == {"contents": "read", "issues": "write", "actions": "read"}
    used = [step["uses"] for step in job["steps"] if "uses" in step]
    assert used and all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", ref) for ref in used)
    assert job["steps"][-1]["run"] == ".github/scripts/quarterly-reminder.sh"
    assert os.access(SCRIPT, os.X_OK)
