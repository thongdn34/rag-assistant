"""Identity of the caller as seen by policy checks (built from the DB or from a JWT)."""

import uuid
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict

Role = Literal["engineer", "hr", "admin"]
ROLES: tuple[Role, ...] = get_args(Role)

AclGroup = Literal["all-staff", "project-MHC-A", "project-MHC-B", "hr-confidential"]
ACL_GROUPS: tuple[AclGroup, ...] = get_args(AclGroup)
PROJECT_CODES: tuple[str, ...] = tuple(
    group.removeprefix("project-") for group in ACL_GROUPS if group.startswith("project-")
)

ROLE_LABELS_VI: dict[Role, str] = {
    "engineer": "Kỹ sư",
    "hr": "Nhân sự",
    "admin": "Quản trị",
}


class UserContext(BaseModel):
    """Immutable caller identity. Lists are tuples so the object is hashable and cannot be mutated."""

    model_config = ConfigDict(frozen=True)

    user_id: uuid.UUID
    username: str
    full_name: str = ""
    role: Role
    department_code: str
    employee_id: uuid.UUID | None = None
    project_codes: tuple[str, ...] = ()
    acl_groups: tuple[str, ...] = ()
