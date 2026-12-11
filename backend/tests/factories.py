"""Small builders shared by tests."""

import uuid

from app.policy import Role, UserContext


def make_ctx(
    role: Role,
    *,
    project_codes: tuple[str, ...] = (),
    acl_groups: tuple[str, ...] = ("all-staff",),
    username: str | None = None,
) -> UserContext:
    return UserContext(
        user_id=uuid.uuid4(),
        username=username or f"{role}.user",
        full_name="Người Dùng Thử",
        role=role,
        department_code={"engineer": "construction", "hr": "hr", "admin": "it"}[role],
        employee_id=uuid.uuid4(),
        project_codes=project_codes,
        acl_groups=acl_groups,
    )


ENGINEER = make_ctx("engineer", project_codes=("MHC-A",), acl_groups=("all-staff", "project-MHC-A"))
HR = make_ctx("hr", acl_groups=("all-staff", "hr-confidential"))
ADMIN = make_ctx(
    "admin",
    project_codes=("MHC-A", "MHC-B"),
    acl_groups=("all-staff", "project-MHC-A", "project-MHC-B", "hr-confidential"),
)
