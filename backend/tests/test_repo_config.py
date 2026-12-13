"""Repository configuration that the running code does not exercise."""

import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("project", ["backend", "embedder", "transcriber", "browser"])
def test_no_project_freezes_its_dependencies_at_a_date(project: str) -> None:
    """A fixed `exclude-newer` hides every later release, security fixes included, from Dependabot; its
    `cooldown` in .github/dependabot.yml already gives the delay."""
    config = tomllib.loads((REPO / project / "pyproject.toml").read_text())
    assert "exclude-newer" not in config.get("tool", {}).get("uv", {})
    lock = tomllib.loads((REPO / project / "uv.lock").read_text())
    assert "exclude-newer" not in lock.get("options", {})
