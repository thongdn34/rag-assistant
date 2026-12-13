"""SQLAlchemy models (SPEC §5). Importing this package registers every table on `Base.metadata`."""

from app.models.audit import AUDIT_EVENTS, AUDIT_SOURCES, AuditLog, LlmUsage, UsedApproval
from app.models.auth import AuthSession
from app.models.base import Base
from app.models.chat import Conversation, Message, Run, RunEvent, RunStep
from app.models.documents import ACL_GROUPS, Chunk, Document, DocumentPage
from app.models.erp import ErpRun
from app.models.learning import Experience, Feedback, Skill, SkillEval
from app.models.org import ROLES, Department, Employee, LeaveBalance, LeaveRequest, Salary, User
from app.models.projects import AcceptanceRecord, Meeting, ProgressItem, Project, Rfi

__all__ = [
    "ACL_GROUPS",
    "AUDIT_EVENTS",
    "AUDIT_SOURCES",
    "ROLES",
    "AcceptanceRecord",
    "AuditLog",
    "AuthSession",
    "LlmUsage",
    "Base",
    "Chunk",
    "Conversation",
    "Department",
    "Document",
    "DocumentPage",
    "Employee",
    "ErpRun",
    "Experience",
    "Feedback",
    "LeaveBalance",
    "LeaveRequest",
    "Meeting",
    "Message",
    "ProgressItem",
    "Project",
    "Rfi",
    "Run",
    "RunEvent",
    "RunStep",
    "Salary",
    "Skill",
    "SkillEval",
    "UsedApproval",
    "User",
]
