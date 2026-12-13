import pytest

from app.policy import (
    ACL_GROUPS,
    TOOL_NAMES,
    TOOLS,
    Role,
    UserContext,
    allowed_tools,
    can_access_project,
    can_read_acl,
    check_tool,
    readable_acl_groups,
    requires_approval,
)
from tests.factories import ADMIN, ENGINEER, HR, make_ctx

E, H, A = "engineer", "hr", "admin"

# tool → (roles allowed, write, requires_approval). Source: SPEC §6 role table.
EXPECTED: dict[str, tuple[frozenset[str], bool, bool]] = {
    "docs.search": (frozenset({E, H, A}), False, False),
    "docs.get_page": (frozenset({E, H, A}), False, False),
    "docs.compare_contract": (frozenset({E, A}), False, False),
    "hr.directory": (frozenset({E, H, A}), False, False),
    "hr.my_leave_balance": (frozenset({E, H, A}), False, False),
    "hr.submit_leave_request": (frozenset({E, H, A}), True, True),
    "hr.get_salary": (frozenset({H, A}), False, False),
    "project.get_project": (frozenset({E, A}), False, False),
    "project.list_rfis": (frozenset({E, A}), False, False),
    "project.create_rfi": (frozenset({E, A}), True, True),
    "project.get_progress": (frozenset({E, A}), False, False),
    "project.get_meeting_minutes": (frozenset({E, A}), False, False),
    "project.save_acceptance_record": (frozenset({E, A}), True, True),
    "extract.acceptance_record": (frozenset({E, A}), False, False),
    "erp.draft_timesheet": (frozenset({E, A}), False, False),
    "erp.submit_timesheet": (frozenset({E, A}), True, True),
    "erp.draft_requisition": (frozenset({E, A}), False, False),
    "erp.submit_requisition": (frozenset({E, A}), True, True),
}
CTX_BY_ROLE: dict[str, UserContext] = {E: ENGINEER, H: HR, A: ADMIN}


def test_registry_has_exactly_the_canonical_tools() -> None:
    assert set(TOOL_NAMES) == set(EXPECTED)
    for name, spec in TOOLS.items():
        assert spec.name == name
        assert name.startswith(f"{spec.server}.")


@pytest.mark.parametrize("tool", sorted(EXPECTED))
def test_tool_flags(tool: str) -> None:
    _, write, approval = EXPECTED[tool]
    assert TOOLS[tool].write is write
    assert TOOLS[tool].requires_approval is approval
    assert requires_approval(tool) is approval


@pytest.mark.parametrize(("role", "tool"), [(role, tool) for role in (E, H, A) for tool in sorted(EXPECTED)])
def test_role_tool_matrix(role: str, tool: str) -> None:
    roles, _, _ = EXPECTED[tool]
    expected = role in roles
    decision = check_tool(CTX_BY_ROLE[role], tool)
    assert decision.allowed is expected
    assert (tool in allowed_tools(CTX_BY_ROLE[role].role)) is expected
    if expected:
        assert decision.reason == ""
    else:
        assert tool in decision.reason
        assert "không được phép" in decision.reason


def test_admin_has_every_tool() -> None:
    assert allowed_tools("admin") == frozenset(TOOL_NAMES)


def test_engineer_never_gets_salary() -> None:
    assert "hr.get_salary" not in allowed_tools("engineer")


def test_unknown_tool_is_denied_and_needs_approval() -> None:
    for ctx in (ENGINEER, HR, ADMIN):
        decision = check_tool(ctx, "hr.delete_everything")
        assert not decision.allowed
        assert "không tồn tại" in decision.reason
    assert requires_approval("hr.delete_everything") is True


@pytest.mark.parametrize(
    ("ctx", "readable"),
    [
        (ENGINEER, {"all-staff", "project-MHC-A"}),
        (HR, {"all-staff", "hr-confidential"}),
        (ADMIN, set(ACL_GROUPS)),
        (make_ctx("admin", acl_groups=()), set(ACL_GROUPS)),
        (make_ctx("engineer", acl_groups=()), set()),
    ],
)
def test_acl(ctx: UserContext, readable: set[str]) -> None:
    assert set(readable_acl_groups(ctx)) == readable
    for group in ACL_GROUPS:
        assert can_read_acl(ctx, group) is (group in readable)
    assert not can_read_acl(ctx, "unknown-group")


@pytest.mark.parametrize(
    ("ctx", "project", "expected"),
    [
        (ENGINEER, "MHC-A", True),
        (ENGINEER, "MHC-B", False),
        (make_ctx("engineer", project_codes=()), "MHC-A", False),
        (HR, "MHC-A", False),
        (make_ctx("hr", project_codes=("MHC-A",)), "MHC-A", False),
        (ADMIN, "MHC-A", True),
        (ADMIN, "MHC-B", True),
        (make_ctx("admin", project_codes=()), "MHC-Z", True),
    ],
)
def test_project_access(ctx: UserContext, project: str, expected: bool) -> None:
    assert can_access_project(ctx, project) is expected


def test_user_context_is_immutable() -> None:
    with pytest.raises(ValueError):
        ENGINEER.role = "admin"  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]


def test_role_literal_rejects_unknown_role() -> None:
    with pytest.raises(ValueError):
        UserContext.model_validate(
            {"user_id": ENGINEER.user_id, "username": "x", "role": "superuser", "department_code": "it"}
        )


def test_unknown_role_has_no_tools() -> None:
    bogus: Role = "superuser"  # type: ignore[assignment]  # pyright: ignore[reportAssignmentType]
    assert allowed_tools(bogus) == frozenset()
