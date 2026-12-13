"""Single source of truth for permissions (SPEC §6). Pure: no DB, no I/O. Used by api and mcp."""

from app.policy.context import ACL_GROUPS, ROLE_LABELS_VI, ROLES, AclGroup, Role, UserContext
from app.policy.redact import REDACTED, JsonValue, is_sensitive_key, redact, redact_text
from app.policy.rules import (
    MEETING_TOOL,
    ROLE_TOOLS,
    Decision,
    acl_denied_reason,
    allowed_tools,
    can_access_project,
    can_read_acl,
    can_read_document,
    check_meeting_access,
    check_tool,
    project_denied_reason,
    readable_acl_groups,
    readable_project_codes,
    requires_approval,
)
from app.policy.tools import TOOL_NAMES, TOOLS, ToolSpec, get_tool

__all__ = [
    "ACL_GROUPS",
    "MEETING_TOOL",
    "REDACTED",
    "ROLES",
    "ROLE_LABELS_VI",
    "ROLE_TOOLS",
    "TOOLS",
    "TOOL_NAMES",
    "AclGroup",
    "Decision",
    "JsonValue",
    "Role",
    "ToolSpec",
    "UserContext",
    "acl_denied_reason",
    "allowed_tools",
    "can_access_project",
    "can_read_acl",
    "can_read_document",
    "check_meeting_access",
    "check_tool",
    "get_tool",
    "is_sensitive_key",
    "project_denied_reason",
    "readable_acl_groups",
    "readable_project_codes",
    "redact",
    "redact_text",
    "requires_approval",
]
