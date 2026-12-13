"""Directory groups → grants, and who may act at all: everything fails closed."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import yaml

from app.auth.directory_map import load_directory_map
from app.policy import (
    ACL_GROUPS,
    ROLES,
    DirectoryMap,
    Grants,
    account_active,
    acl_groups_for,
    directory_fresh,
    grants_from_claims,
    parse_directory_map,
)
from devtools.mock_idp import DEFAULT_DIRECTORY
from scripts.seed import USERS
from tests.db.conftest import BACKEND_DIR

EXAMPLE_MAP = BACKEND_DIR.parent / "deploy" / "directory-map.example.yml"
ENGINEER = "20000000-0000-4000-8000-000000000001"
HR = "20000000-0000-4000-8000-000000000002"
ADMIN = "20000000-0000-4000-8000-000000000003"
PROJECT_A = "30000000-0000-4000-8000-00000000000a"
PROJECT_B = "30000000-0000-4000-8000-00000000000b"
NOW = datetime(2026, 12, 14, tzinfo=UTC)


@pytest.fixture(scope="module")
def directory() -> DirectoryMap:
    return load_directory_map(EXAMPLE_MAP)


def _grants(directory: DirectoryMap, *groups: str) -> Grants:
    result = grants_from_claims({"groups": list(groups)}, directory)
    assert isinstance(result, Grants), result
    return result


def test_each_role_gets_what_the_policy_gives(directory: DirectoryMap) -> None:
    engineer = _grants(directory, ENGINEER, PROJECT_A.upper())
    assert (engineer.role, engineer.department_code) == ("engineer", "construction")
    assert engineer.project_codes == ("MHC-A",)
    assert engineer.acl_groups == ("all-staff", "project-MHC-A")
    assert _grants(directory, ENGINEER).acl_groups == ("all-staff",)
    assert _grants(directory, ENGINEER, PROJECT_A, PROJECT_B).project_codes == ("MHC-A", "MHC-B")

    # A project group never widens what hr reads, and admins need none.
    hr = _grants(directory, HR, PROJECT_A)
    assert (hr.project_codes, hr.acl_groups) == ((), ("all-staff", "hr-confidential"))
    admin = _grants(directory, ADMIN)
    assert (admin.project_codes, admin.acl_groups) == (("MHC-A", "MHC-B"), ACL_GROUPS)
    # No project group gives an engineer the HR documents.
    assert "hr-confidential" not in _grants(directory, ENGINEER, PROJECT_A, PROJECT_B).acl_groups


def test_the_seeded_demo_accounts_agree_with_the_policy() -> None:
    """The access review compares accounts with `acl_groups_for`; the seed must not disagree with it."""
    assert {user["role"] for user in USERS} == set(ROLES)
    for user in USERS:
        assert set(user["acl_groups"]) == set(acl_groups_for(user["role"], user["project_codes"]))


@pytest.mark.parametrize(
    ("claims", "refusal"),
    [
        ({}, "no_role"),
        ({"groups": []}, "no_role"),
        ({"groups": ENGINEER}, "no_role"),
        ({"groups": [PROJECT_A]}, "no_role"),
        ({"groups": ["90000000-0000-4000-8000-000000000009"]}, "no_role"),
        ({"groups": [ENGINEER, HR]}, "several_roles"),
        ({"groups": [ENGINEER, ADMIN]}, "several_roles"),
        ({"_claim_names": {"groups": "src1"}}, "groups_overage"),
        ({"hasgroups": True, "groups": [ADMIN]}, "groups_overage"),
    ],
)
def test_anything_undecidable_is_refused(
    directory: DirectoryMap, claims: dict[str, Any], refusal: str
) -> None:
    assert grants_from_claims(claims, directory) == refusal


def test_unknown_groups_are_ignored(directory: DirectoryMap) -> None:
    assert _grants(directory, ADMIN, "90000000-0000-4000-8000-000000000009").role == "admin"


@pytest.mark.parametrize(
    "groups",
    [
        None,
        {},
        {"engineers": {"role": "engineer", "department": "construction"}},
        {ENGINEER: {"role": "superuser", "department": "it"}},
        {ENGINEER: {"role": "engineer"}},
        {ENGINEER: {"role": "engineer", "department": " "}},
        {ENGINEER: {"role": "engineer", "department": "construction", "acl": ["hr-confidential"]}},
        {ENGINEER: {"role": "engineer", "department": "construction", "project": "MHC-A"}},
        {PROJECT_A: {"project": "MHC-Z"}},
        {PROJECT_A: {"project": "MHC-A"}},  # no role for anybody
        {ADMIN: "admin"},
        {
            ADMIN: {"role": "admin", "department": "it"},
            "{" + ADMIN + "}": {"project": "MHC-A"},
        },
    ],
)
def test_a_bad_directory_map_is_refused(groups: Any) -> None:
    with pytest.raises(ValueError, match="(?i)directory map"):
        parse_directory_map({"groups": groups})


def test_an_unreadable_map_file_is_refused(tmp_path: Any) -> None:
    with pytest.raises(ValueError, match="DIRECTORY_MAP_FILE"):
        load_directory_map(tmp_path / "missing.yml")
    broken = tmp_path / "broken.yml"
    broken.write_text("groups: [unclosed", encoding="utf-8")
    with pytest.raises(ValueError, match="DIRECTORY_MAP_FILE"):
        load_directory_map(broken)


def test_the_mock_directory_matches_the_example_map(directory: DirectoryMap) -> None:
    users = {u["key"]: u for u in yaml.safe_load(DEFAULT_DIRECTORY.read_text(encoding="utf-8"))["users"]}
    for key, role in (("engineer", "engineer"), ("hr", "hr"), ("admin", "admin")):
        assert _grants(directory, *users[key]["groups"]).role == role
    assert grants_from_claims({"groups": users["no-group"]["groups"]}, directory) == "no_role"
    assert grants_from_claims({"groups": users["two-roles"]["groups"]}, directory) == "several_roles"


@pytest.mark.parametrize(
    ("mode", "external_id", "disabled", "synced", "active"),
    [
        ("demo", None, None, None, True),
        ("demo", "oid", None, NOW, False),  # an SSO user cannot be picked on a demo login screen
        ("demo", None, NOW, None, False),
        ("oidc", "oid", None, NOW, True),
        ("oidc", None, None, NOW, False),  # seeded demo accounts cannot act with SSO
        ("oidc", "oid", NOW, NOW, False),
        ("oidc", "oid", None, None, False),  # revoked, or the role was taken away
    ],
)
def test_who_may_act(
    mode: Any, external_id: str | None, disabled: datetime | None, synced: datetime | None, active: bool
) -> None:
    assert (
        account_active(mode, external_id=external_id, disabled_at=disabled, directory_synced_at=synced)
        is active
    )


def test_directory_data_goes_stale() -> None:
    day = timedelta(hours=24)
    assert directory_fresh(NOW - timedelta(hours=23), now=NOW, max_age=day)
    assert not directory_fresh(NOW - day, now=NOW, max_age=day)
    assert not directory_fresh(None, now=NOW, max_age=day)
