"""Repository configuration that the running code does not exercise."""

import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

from app.core.settings import Settings
from app.models import Base

REPO = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("project", ["backend", "embedder", "transcriber", "browser"])
def test_no_project_freezes_its_dependencies_at_a_date(project: str) -> None:
    """A fixed `exclude-newer` hides every later release, security fixes included, from Dependabot; its
    `cooldown` in .github/dependabot.yml already gives the delay."""
    config = tomllib.loads((REPO / project / "pyproject.toml").read_text())
    assert "exclude-newer" not in config.get("tool", {}).get("uv", {})
    lock = tomllib.loads((REPO / project / "uv.lock").read_text())
    assert "exclude-newer" not in lock.get("options", {})


_GOVERNANCE = sorted((REPO / "docs" / "governance").glob("*.md"))


@pytest.mark.parametrize("path", _GOVERNANCE, ids=lambda path: path.name)
def test_a_governance_document_is_a_draft_unless_somebody_signed_it(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    approver = re.search(r"(?m)^Approved by:[ \t]*(\S.*)?$", text)
    assert "Status: DRAFT" in text or (approver and approver.group(1))


def test_the_data_processing_review_names_every_table() -> None:
    assert _GOVERNANCE, "no governance documents found"
    review = (REPO / "docs" / "governance" / "data-processing-review.md").read_text(encoding="utf-8")
    unnamed = sorted(name for name in Base.metadata.tables if f"`{name}`" not in review)
    assert unnamed == []


def test_every_retention_setting_is_in_the_policy_and_the_env_example() -> None:
    names = sorted(name.upper() for name in Settings.model_fields if name.startswith("retention_"))
    assert len(names) == 5
    policy = (REPO / "docs" / "governance" / "pii-retention-policy.md").read_text(encoding="utf-8")
    example = (REPO / ".env.example").read_text(encoding="utf-8")
    for name in names:
        assert f"`{name}`" in policy
        assert f"# {name}=0" in example


def test_the_ci_eval_stack_gets_its_settings_through_env(tmp_path: Path) -> None:
    """The containers read `.env`, not the job's environment: docker-compose.yml passes none of these.
    The step's own commands are run here, up to the first `docker` one."""
    job = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    steps = job["jobs"]["evals"]["steps"]
    start = next(step["run"] for step in steps if step.get("name", "").startswith("Start the stack"))
    shutil.copy(REPO / ".env.example", tmp_path / ".env.example")
    subprocess.run(["bash", "-euc", start[: start.index("docker compose")]], cwd=tmp_path, check=True)
    lines = (tmp_path / ".env").read_text(encoding="utf-8").splitlines()
    expected = job["jobs"]["evals"]["env"]
    assert expected["EMBEDDINGS_PROVIDER"] == "hash" and expected["LLM_PROVIDER"] == "mock"
    for name, value in expected.items():
        assert [line for line in lines if line.startswith(f"{name}=")] == [f"{name}={value}"], name
