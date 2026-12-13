"""Role → tool permissions and data-access rules. Pure functions: no DB, no I/O."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from app.policy.context import ACL_GROUPS, PROJECT_CODES, ROLE_LABELS_VI, Role, UserContext
from app.policy.tools import TOOL_NAMES, TOOLS

_ENGINEER_TOOLS: frozenset[str] = frozenset(
    {
        "docs.search",
        "docs.get_page",
        "docs.compare_contract",
        "project.get_project",
        "project.list_rfis",
        "project.get_progress",
        "project.get_meeting_minutes",
        "project.create_rfi",
        "project.save_acceptance_record",
        "hr.directory",
        "hr.my_leave_balance",
        "hr.submit_leave_request",
        "extract.acceptance_record",
        "erp.draft_timesheet",
        "erp.submit_timesheet",
        "erp.draft_requisition",
        "erp.submit_requisition",
    }
)
_HR_TOOLS: frozenset[str] = frozenset(
    {
        "docs.search",
        "docs.get_page",
        "hr.directory",
        "hr.my_leave_balance",
        "hr.submit_leave_request",
        "hr.get_salary",
    }
)

ROLE_TOOLS: dict[Role, frozenset[str]] = {
    "engineer": _ENGINEER_TOOLS,
    "hr": _HR_TOOLS,
    "admin": frozenset(TOOL_NAMES),
}


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    reason: str
    """User-facing explanation in Vietnamese (empty when allowed)."""


def allowed_tools(role: Role) -> frozenset[str]:
    return ROLE_TOOLS.get(role, frozenset())


def check_tool(ctx: UserContext, tool: str) -> Decision:
    """May `ctx` call `tool` at all? Per-record checks (ACL, project) are separate."""
    spec = TOOLS.get(tool)
    if spec is None:
        return Decision(False, f"Công cụ “{tool}” không tồn tại.")
    if tool not in allowed_tools(ctx.role):
        role_label = ROLE_LABELS_VI.get(ctx.role, ctx.role)
        return Decision(
            False,
            f"Vai trò {role_label} không được phép dùng công cụ “{spec.label_vi}” ({tool}).",
        )
    return Decision(True, "")


def requires_approval(tool: str) -> bool:
    """Write tools that must be confirmed by the user before they run. Unknown tools → True (fail safe)."""
    spec = TOOLS.get(tool)
    return True if spec is None else spec.requires_approval


AuthMode = Literal["demo", "oidc"]


def account_active(
    mode: AuthMode,
    *,
    external_id: str | None,
    disabled_at: datetime | None,
    directory_synced_at: datetime | None,
) -> bool:
    """May this account act at all under the deployment's sign-on mode?

    A demo deployment never acts as an SSO user (its accounts sign in with one click), and an SSO deployment
    acts only as a user the directory vouched for. A disabled account is refused in both.
    """
    if disabled_at is not None:
        return False
    if mode == "demo":
        return external_id is None
    return external_id is not None and directory_synced_at is not None


def directory_fresh(directory_synced_at: datetime | None, *, now: datetime, max_age: timedelta) -> bool:
    """Was the user's directory data read recently enough for a channel that has no sign-in of its own?"""
    return directory_synced_at is not None and now - directory_synced_at < max_age


def acl_groups_for(role: Role, project_codes: Sequence[str]) -> tuple[str, ...]:
    """The ACL groups a user of `role` with these projects gets (SSO mapping and access review)."""
    if role == "admin":
        return ACL_GROUPS
    if role == "hr":
        return ("all-staff", "hr-confidential")
    wanted = {"all-staff", *(f"project-{code}" for code in project_codes)}
    return tuple(group for group in ACL_GROUPS if group in wanted)


def project_codes_for(role: Role, member_of: Sequence[str]) -> tuple[str, ...]:
    """The projects a user gets from the project groups they are in: engineers those, admins every project,
    hr none."""
    if role == "admin":
        return PROJECT_CODES
    if role == "hr":
        return ()
    return tuple(code for code in PROJECT_CODES if code in set(member_of))


def readable_acl_groups(ctx: UserContext) -> tuple[str, ...]:
    """ACL groups whose documents `ctx` may read (for SQL filters). Admin reads every group."""
    if ctx.role == "admin":
        return tuple(dict.fromkeys((*ACL_GROUPS, *ctx.acl_groups)))
    return ctx.acl_groups


def can_read_acl(ctx: UserContext, acl_group: str) -> bool:
    return acl_group in readable_acl_groups(ctx)


def readable_project_codes(ctx: UserContext) -> tuple[str, ...] | None:
    """Projects whose data `ctx` may read; `None` means every project (admin).

    Engineers: only their own projects. HR (and any other role): none. SQL filters use this helper so
    they cannot drift from `can_access_project`.
    """
    if ctx.role == "admin":
        return None
    if ctx.role == "engineer":
        return ctx.project_codes
    return ()


def can_access_project(ctx: UserContext, project_code: str) -> bool:
    """Engineers: only their own projects. HR: no project data. Admin: every project."""
    codes = readable_project_codes(ctx)
    return codes is None or project_code in codes


def can_read_document(ctx: UserContext, *, acl_group: str, project_code: str | None) -> bool:
    """A document is readable when its ACL group is readable and it is company-wide (no project) or
    belongs to a project the user may access. `app/search` mirrors this rule in SQL."""
    return can_read_acl(ctx, acl_group) and (project_code is None or can_access_project(ctx, project_code))


MEETING_TOOL = "project.get_meeting_minutes"


def check_meeting_access(ctx: UserContext, project_code: str | None = None) -> Decision:
    """May `ctx` upload and read meeting recordings (of `project_code`)? The same rule as the tool."""
    decision = check_tool(ctx, MEETING_TOOL)
    if decision.allowed and project_code is not None and not can_access_project(ctx, project_code):
        return Decision(False, project_denied_reason(project_code))
    return decision


def check_teams_conversation(conversation_type: str | None) -> Decision:
    """May the assistant answer in this Teams conversation? Only a private chat with the sender: in a group
    chat or a channel every member would read data fetched with the sender's permissions."""
    if conversation_type == "personal":
        return Decision(True, "")
    return Decision(False, "Trợ lý chỉ trả lời trong trò chuyện riêng. Vui lòng nhắn trực tiếp cho trợ lý.")


def can_quote_outside(*, acl_group: str, project_code: str | None) -> bool:
    """May a document's text be copied into a chat whose readers are unknown? Company-wide documents only."""
    return acl_group == "all-staff" and project_code is None


def can_review_learning(ctx: UserContext) -> bool:
    """May `ctx` approve and replay-test learned skills and experiences? Admins only."""
    return ctx.role == "admin"


def project_denied_reason(project_code: str) -> str:
    return f"Bạn không có quyền truy cập dữ liệu dự án {project_code}."


def acl_denied_reason() -> str:
    return "Bạn không có quyền xem tài liệu này."
