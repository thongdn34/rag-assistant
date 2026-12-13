"""Domain errors raised by services and mapped by each transport (REST status codes, MCP error results).

Messages are user-facing Vietnamese and must never contain data the caller may not see.
"""


class DomainError(Exception):
    audit_detail: str | None = None
    """Extra, PII-free text for the tool's audit row (e.g. which record holds the details)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class AccessDenied(DomainError):
    """Policy denial (role, project or document ACL). REST 403; MCP `tool_denied`."""


class NotFound(DomainError):
    """The referenced record does not exist (or is hidden from the caller). REST 404."""


class InvalidInput(DomainError):
    """Arguments failed validation (dates, statuses, balances, schemas). REST 422."""


class Conflict(DomainError):
    """The request conflicts with the current state (e.g. a document still processing). REST 409."""
