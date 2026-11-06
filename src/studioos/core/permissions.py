"""Agent permission vocabulary. Agents may never hold governance-bypassing permissions."""
from __future__ import annotations

from enum import Enum
from typing import Iterable

from .exceptions import PermissionDenied, ValidationFailed


class AgentPermission(str, Enum):
    READ_PROJECT = "read_project"
    READ_MEMORY = "read_memory"
    WRITE_MEMORY = "write_memory"
    WRITE_DOCS = "write_docs"
    WRITE_CODE = "write_code"
    RUN_TESTS = "run_tests"
    READ_REPO = "read_repo"
    UPDATE_TASKS = "update_tasks"
    REQUEST_APPROVAL = "request_approval"


# Agents can only REQUEST these via approvals; a human performs/authorizes them.
FORBIDDEN_FOR_AGENTS = frozenset({
    "purchase", "paid_subscription", "external_publish", "delete_data",
    "production_release", "push_protected_branch", "modify_governance", "approve_requests",
})

_VALID = {p.value for p in AgentPermission}


def validate_permissions(perms: Iterable[str]) -> list[str]:
    out: list[str] = []
    for p in perms:
        if p in FORBIDDEN_FOR_AGENTS:
            raise ValidationFailed(f"permission '{p}' can never be granted to an agent")
        if p not in _VALID:
            raise ValidationFailed(f"unknown permission '{p}'")
        if p not in out:
            out.append(p)
    return out


def require_permission(granted: Iterable[str], needed: AgentPermission, who: str = "agent") -> None:
    if needed.value not in set(granted):
        raise PermissionDenied(f"{who} lacks permission '{needed.value}'")
