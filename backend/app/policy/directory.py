"""Directory groups → app grants (SPEC §6). Pure: the parsed map and the ID token's claims in, grants or a
refusal out. The map names only role, department and project; ACL groups come from `acl_groups_for`."""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast

from app.policy.context import PROJECT_CODES, ROLES, Role
from app.policy.rules import acl_groups_for, project_codes_for

Refusal = Literal["no_role", "several_roles", "groups_overage"]


@dataclass(frozen=True, slots=True)
class RoleGroup:
    role: Role
    department_code: str


@dataclass(frozen=True, slots=True)
class DirectoryMap:
    """Entra group object id (lowercase) → what membership gives."""

    roles: Mapping[str, RoleGroup]
    projects: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class Grants:
    role: Role
    department_code: str
    project_codes: tuple[str, ...]
    acl_groups: tuple[str, ...]


def parse_directory_map(data: object) -> DirectoryMap:
    """`{groups: {<guid>: {role, department} | {project}}}` → `DirectoryMap`. Raises ValueError: a map with a
    typo must stop the api from starting, not quietly give somebody less or more."""
    groups = cast("dict[Any, Any]", data).get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, dict) or not groups:
        raise ValueError("The directory map needs a non-empty `groups` mapping.")
    roles: dict[str, RoleGroup] = {}
    projects: dict[str, str] = {}
    seen: set[str] = set()
    for raw_key, raw_value in cast("dict[Any, Any]", groups).items():
        try:
            key = str(uuid.UUID(str(raw_key)))
        except ValueError:
            raise ValueError(f"Directory map: {raw_key!r} is not a group object id (GUID).") from None
        if key in seen:
            raise ValueError(f"Directory map: group {key} is listed twice.")
        seen.add(key)
        value = cast("dict[Any, Any]", raw_value) if isinstance(raw_value, dict) else {}
        if set(value) == {"role", "department"}:
            role, department = value["role"], value["department"]
            if role not in ROLES:
                raise ValueError(f"Directory map: unknown role {role!r}.")
            if not isinstance(department, str) or not department.strip():
                raise ValueError(f"Directory map: group {key} needs a department code.")
            roles[key] = RoleGroup(role, department.strip())
        elif set(value) == {"project"}:
            project = value["project"]
            if project not in PROJECT_CODES:
                raise ValueError(f"Directory map: unknown project {project!r}.")
            projects[key] = str(project)
        else:
            raise ValueError(f"Directory map: group {key} needs `role` and `department`, or `project` only.")
    if not roles:
        raise ValueError("The directory map gives no role to anybody.")
    return DirectoryMap(roles=roles, projects=projects)


def _overage(claims: Mapping[str, Any]) -> bool:
    """Entra leaves the groups out of a token and points elsewhere when a user is in too many."""
    names = claims.get("_claim_names")
    in_claim_names = isinstance(names, dict) and "groups" in names
    return in_claim_names or bool(claims.get("hasgroups"))


def grants_from_claims(claims: Mapping[str, Any], directory: DirectoryMap) -> Grants | Refusal:
    """Exactly one role group; project groups add projects; other groups are ignored. Anything the token
    does not let us decide is refused."""
    if _overage(claims):
        return "groups_overage"
    groups = claims.get("groups")
    if not isinstance(groups, list):
        return "no_role"
    ids = {item.lower() for item in cast("list[Any]", groups) if isinstance(item, str)}
    held = sorted(ids & directory.roles.keys())
    if not held:
        return "no_role"
    if len(held) > 1:
        return "several_roles"
    role_group = directory.roles[held[0]]
    member_of = [code for group, code in directory.projects.items() if group in ids]
    project_codes = project_codes_for(role_group.role, member_of)
    return Grants(
        role=role_group.role,
        department_code=role_group.department_code,
        project_codes=project_codes,
        acl_groups=acl_groups_for(role_group.role, project_codes),
    )
