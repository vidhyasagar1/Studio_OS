"""Per-project authorization: explicit membership with five roles, separate from global studio roles.

* 'open' projects keep legacy behaviour (global permissions only). 'members' projects require membership.
* A global permission is ALWAYS still required by the calling service; membership adds a project-level capability check.
* Global studio ownership is administration only: a studio owner may administer membership and access mode of any project
  but gains no operate/review/execute rights on a members-only project unless they are a member.
* Agents never have membership: in a members-only project an agent may only 'view'/'contribute' while it has an open task
  assigned in that project. System principals (scheduler, director) are trusted infrastructure.
"""
from __future__ import annotations

import sqlite3
from typing import Optional

from pydantic import BaseModel

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import ConflictError, NotFoundError, PermissionDenied, ValidationFailed
from ..core.identity import Permission, Principal, PrincipalType

ROLES = ("owner", "admin", "operator", "reviewer", "viewer")
CAPABILITIES = ("view", "contribute", "operate", "execute", "review", "admin", "own")
ROLE_CAPS: dict[str, frozenset[str]] = {
    "viewer": frozenset({"view"}),
    "reviewer": frozenset({"view", "review"}),
    "operator": frozenset({"view", "contribute", "operate", "execute"}),
    "admin": frozenset({"view", "contribute", "operate", "execute", "review", "admin"}),
    "owner": frozenset(CAPABILITIES),
}
GRANTABLE_BY_ADMIN = {"viewer", "reviewer", "operator"}      # admins cannot create admins/owners; owners can
AGENT_CAPS = frozenset({"view", "contribute"})

# Fine-grained capabilities. Every coarse capability above is exactly the set of fine capabilities listed here, so a role holds a
# fine capability iff it holds the coarse capability that contains it. Services may check either vocabulary; docs/PROJECT_PERMISSION_MATRIX.md
# is generated from these tables and a test fails if it drifts.
FINE_OF_COARSE: dict[str, frozenset[str]] = {
    "view": frozenset({"project.read", "task.read", "memory.read", "budget.read", "unity.inspect"}),
    "contribute": frozenset({"task.create", "task.update", "memory.write"}),
    "operate": frozenset({"task.assign", "workflow.create"}),
    "execute": frozenset({"workflow.execute", "unity.execute"}),
    "review": frozenset({"task.review"}),
    "admin": frozenset({"project.update", "project.manage_members", "budget.manage", "agent.manage"}),
    "own": frozenset({"project.archive"}),
}
FINE_CAPABILITIES = tuple(sorted(c for s in FINE_OF_COARSE.values() for c in s))
COARSE_OF_FINE: dict[str, str] = {f: c for c, s in FINE_OF_COARSE.items() for f in s}
ROLE_FINE: dict[str, frozenset[str]] = {
    r: frozenset(f for c in caps for f in FINE_OF_COARSE[c]) for r, caps in ROLE_CAPS.items()}
AGENT_FINE = frozenset(f for c in AGENT_CAPS for f in FINE_OF_COARSE[c])


def permission_matrix_markdown() -> str:
    """Markdown of the role x capability matrices, generated from the tables above (docs/PROJECT_PERMISSION_MATRIX.md embeds it
    and a test fails if the document drifts from the code)."""
    roles = ("viewer", "reviewer", "operator", "admin", "owner")
    lines = ["| Fine capability | Coarse group | " + " | ".join(roles) + " |", "|---|---|" + "---|" * len(roles)]
    for fine in FINE_CAPABILITIES:
        lines.append(f"| `{fine}` | {COARSE_OF_FINE[fine]} | " + " | ".join("x" if fine in ROLE_FINE[r] else "" for r in roles) + " |")
    lines += ["", "| Coarse capability | Fine capabilities it contains |", "|---|---|"]
    for coarse in CAPABILITIES:
        lines.append(f"| `{coarse}` | " + ", ".join(f"`{f}`" for f in sorted(FINE_OF_COARSE[coarse])) + " |")
    lines += ["", "Agents (in a members-only project, and only while assigned an open task there): "
              + ", ".join(f"`{c}`" for c in sorted(AGENT_CAPS)) + " groups only."]
    return chr(10).join(lines)


class Member(BaseModel):
    id: int
    project_id: int
    operator: str
    role: str
    added_by: str
    added_at: str


class ProjectAccess:
    def __init__(self, conn: sqlite3.Connection, identity, audit=None):
        self.conn, self.identity, self.audit = conn, identity, audit

    # ----------------------------------------------------------------- reads
    def access_mode(self, project_id: int) -> str:
        r = self.conn.execute("SELECT access_mode FROM projects WHERE id=? AND deleted_at IS NULL", (project_id,)).fetchone()
        if r is None:                              # a deleted (tombstoned) project is gone for every access decision
            raise NotFoundError(f"project {project_id} not found")
        return r[0]

    def members(self, project_id: int) -> list[Member]:
        return [Member(**dict(r)) for r in self.conn.execute(
            "SELECT * FROM project_members WHERE project_id=? ORDER BY id", (project_id,))]

    def role_of(self, project_id: int, operator: str) -> Optional[str]:
        r = self.conn.execute("SELECT role FROM project_members WHERE project_id=? AND operator=?",
                              (project_id, operator)).fetchone()
        return r[0] if r else None

    def history(self, project_id: int) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM project_member_events WHERE project_id=? ORDER BY id", (project_id,))]

    # ---------------------------------------------------------- authorization
    def check(self, principal, project_id: int, capability: str) -> Optional[str]:
        """None if allowed, else the reason. Never raises for a denial (authentication failures are denials too)."""
        if capability not in CAPABILITIES and capability not in FINE_CAPABILITIES:
            return f"unknown capability '{capability}'"
        try:
            p = self.identity.verify(principal)
        except PermissionDenied as e:             # includes AuthenticationError
            return str(e)
        if p.type is PrincipalType.SYSTEM:
            return None
        mode = self.access_mode(project_id)
        if p.type is PrincipalType.AGENT:
            if capability not in AGENT_CAPS and capability not in AGENT_FINE:
                return f"agents cannot '{capability}' project resources"
            if mode == "open":
                return None
            agent_id = p.id.split(":", 1)[-1]
            n = self.conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE project_id=? AND assignee_agent_id=? AND archived_at IS NULL AND deleted_at IS NULL "
                "AND status NOT IN ('completed','cancelled')", (project_id, agent_id)).fetchone()[0]
            return None if n else f"agent '{agent_id}' has no open task in project {project_id}"
        # human
        if capability == "project.manage_members" and p.role == "owner":
            return None                           # studio administration: may administer membership of any project
        if mode == "open":
            return None
        role = self.role_of(project_id, p.id)
        if role is None:
            return f"'{p.id}' is not a member of project {project_id}"
        if capability not in ROLE_CAPS[role] and capability not in ROLE_FINE[role]:
            return f"project role '{role}' lacks '{capability}'"
        return None

    def require(self, principal, project_id: int, capability: str):
        why = self.check(principal, project_id, capability)
        if why is not None:
            if self.audit:
                self.audit.log(principal if not isinstance(principal, str) else "unknown", "project.access_denied",
                               "project", str(project_id), category="security", project_id=project_id, result="denied",
                               details={"capability": capability, "reason": why})
            raise PermissionDenied(why)
        return self.identity.verify(principal)

    def authorize(self, actor, project_id: int, capability: str, *, task=None,
                  human_perm: Optional[Permission] = Permission.OPERATE) -> Optional[Principal]:
        """Service-boundary authorization shared by every project-scoped service (TaskManager, WorkflowEngine, MemoryManager...).
        * A Principal is always verified (forged, expired and signed-out ones are refused).
        * An AGENT principal may only touch the task assigned to it, in every project mode.
        * Members-only projects need a verified principal, the global permission (humans, when `human_perm`) and the project
          capability. SYSTEM principals are trusted infrastructure.
        * Legacy `open` projects keep global-permission-only behaviour and still accept plain-string actors (documented gap that the
          administrative open -> members transition closes per project).
        Returns the verified principal (None for a plain-string actor in an open project)."""
        verified = self.identity.verify(actor) if isinstance(actor, Principal) else None
        if verified is not None and verified.type is PrincipalType.AGENT and task is not None:
            if task.assignee_agent_id != verified.id.split(":", 1)[-1]:
                self._deny_access(actor, project_id, f"agent '{verified.id}' is not assigned to task {task.id}", capability)
        if self.access_mode(project_id) == "open":
            return verified
        if verified is None:
            self._deny_access(actor, project_id, f"project {project_id} is members-only: a verified principal is required", capability)
        if verified.type is PrincipalType.HUMAN and human_perm is not None:
            self.identity.require_human(verified, human_perm)
        self.require(verified, project_id, capability)
        return verified

    def _deny_access(self, actor, project_id: int, why: str, capability: str = "") -> None:
        if self.audit:
            self.audit.log(actor if isinstance(actor, Principal) else "unknown", "task.access_denied", "project",
                           str(project_id), category="security", project_id=project_id, result="denied",
                           details={"capability": capability, "reason": why})
        raise PermissionDenied(why)

    def visible_project_ids(self, principal, all_ids: list[int]) -> list[int]:
        """Projects the caller may at least view. Signed-out callers (None) see only 'open' projects."""
        out = []
        for pid in all_ids:
            if principal is None:
                if self.access_mode(pid) == "open":
                    out.append(pid)
            elif self.check(principal, pid, "view") is None:
                out.append(pid)
        return out

    # ------------------------------------------------------------ membership
    def _event(self, project_id, operator, action, role_from, role_to, actor) -> None:
        self.conn.execute(
            "INSERT INTO project_member_events (project_id,operator,action,role_from,role_to,actor,at) VALUES (?,?,?,?,?,?,?)",
            (project_id, operator, action, role_from, role_to, actor, utcnow_iso()))

    def _owner_count(self, project_id: int, excluding: Optional[str] = None) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM project_members WHERE project_id=? AND role='owner' AND operator<>?",
            (project_id, excluding or "")).fetchone()[0]

    def _authorize_grant(self, principal, project_id: int, role: str):
        """Admins may grant viewer/reviewer/operator; granting or removing admin/owner needs a project owner (or the
        global studio owner acting as administrator). Returns the verified human."""
        p = self.identity.require_human(principal, Permission.OPERATE)
        self.require(p, project_id, "project.manage_members")
        if role not in GRANTABLE_BY_ADMIN and p.role != "owner" and self.role_of(project_id, p.id) != "owner":
            self._deny(p, project_id, f"granting '{role}' needs a project owner")
        return p

    def _deny(self, p, project_id, why):
        if self.audit:
            self.audit.log(p, "project.membership_denied", "project", str(project_id), category="security",
                           project_id=project_id, result="denied", details={"reason": why})
        raise PermissionDenied(why)

    def _active_operator(self, name: str) -> None:
        if self.conn.execute("SELECT 1 FROM operators WHERE name=? AND active=1", (name,)).fetchone() is None:
            raise NotFoundError(f"active operator '{name}' not found")

    def add_member(self, project_id: int, operator: str, role: str, principal) -> Member:
        if role not in ROLES:
            raise ValidationFailed(f"role must be one of {ROLES}")
        self.access_mode(project_id)
        p = self._authorize_grant(principal, project_id, role)
        self._active_operator(operator)
        try:
            with transaction(self.conn):
                self.conn.execute("INSERT INTO project_members (project_id,operator,role,added_by,added_at) VALUES (?,?,?,?,?)",
                                  (project_id, operator, role, p.id, utcnow_iso()))
                self._event(project_id, operator, "added", None, role, p.id)
                if self.audit:
                    self.audit.log(p, "project.member_added", "project", str(project_id), category="governance",
                                   project_id=project_id, details={"operator": operator, "role": role})
        except sqlite3.IntegrityError:
            raise ConflictError(f"'{operator}' is already a member; change their role instead") from None
        return next(m for m in self.members(project_id) if m.operator == operator)

    def set_role(self, project_id: int, operator: str, role: str, principal) -> Member:
        if role not in ROLES:
            raise ValidationFailed(f"role must be one of {ROLES}")
        current = self.role_of(project_id, operator)
        if current is None:
            raise NotFoundError(f"'{operator}' is not a member of project {project_id}")
        p = self._authorize_grant(principal, project_id, role)
        if current not in GRANTABLE_BY_ADMIN and p.role != "owner" and self.role_of(project_id, p.id) != "owner":
            self._deny(p, project_id, f"changing an '{current}' needs a project owner")
        if current == "owner" and role != "owner" and self._owner_count(project_id, operator) == 0:
            raise ValidationFailed("a project must keep at least one owner")
        with transaction(self.conn):
            self.conn.execute("UPDATE project_members SET role=? WHERE project_id=? AND operator=?", (role, project_id, operator))
            self._event(project_id, operator, "role_changed", current, role, p.id)
            if self.audit:
                self.audit.log(p, "project.member_role_changed", "project", str(project_id), category="governance",
                               project_id=project_id, details={"operator": operator, "from": current, "to": role})
        return next(m for m in self.members(project_id) if m.operator == operator)

    def remove_member(self, project_id: int, operator: str, principal) -> None:
        current = self.role_of(project_id, operator)
        if current is None:
            raise NotFoundError(f"'{operator}' is not a member of project {project_id}")
        p = self._authorize_grant(principal, project_id, current)
        if current == "owner" and self._owner_count(project_id, operator) == 0:
            raise ValidationFailed("a project must keep at least one owner")
        with transaction(self.conn):
            self.conn.execute("DELETE FROM project_members WHERE project_id=? AND operator=?", (project_id, operator))
            self._event(project_id, operator, "removed", current, None, p.id)
            if self.audit:
                self.audit.log(p, "project.member_removed", "project", str(project_id), category="governance",
                               project_id=project_id, details={"operator": operator, "role": current})

    def bootstrap(self, project_id: int, principal) -> None:
        """First-time setup of a project created by `principal`: members-only, creator is the project owner. Refuses
        projects that already have members or are not 'open' (so it cannot be used to seize an existing project)."""
        p = self.identity.require_human(principal, Permission.OPERATE)
        if self.members(project_id) or self.access_mode(project_id) != "open":
            raise PermissionDenied("project is already configured; use the membership operations")
        with transaction(self.conn):
            self.conn.execute("UPDATE projects SET access_mode='members' WHERE id=?", (project_id,))
            self.conn.execute("INSERT INTO project_members (project_id,operator,role,added_by,added_at) VALUES (?,?,?,?,?)",
                              (project_id, p.id, "owner", p.id, utcnow_iso()))
            self._event(project_id, p.id, "added", None, "owner", p.id)
            self._event(project_id, "*", "access_mode_changed", "open", "members", p.id)
            if self.audit:
                self.audit.log(p, "project.access_mode_changed", "project", str(project_id), category="governance",
                               project_id=project_id, details={"from": "open", "to": "members", "bootstrap": True})

    # ------------------------------------------------- controlled open -> members transition
    def open_projects(self) -> list[dict]:
        """Legacy projects that still use global-permission-only access (the administrator's worklist)."""
        return [{"project_id": r["id"], "name": r["name"]} for r in self.conn.execute(
            "SELECT id, name FROM projects WHERE access_mode='open' ORDER BY id")]

    def recommend_members(self, project_id: int) -> list[dict]:
        """Suggested project roles for a legacy project (advice only; nothing is applied). The recommendation starts from the global
        role (studio owner -> admin, approver -> reviewer, operator -> operator, viewer -> viewer) and demotes an operator with no
        recorded activity in THIS project to viewer, so access is not handed out wholesale."""
        out = []
        for o in self.identity.list_operators():
            if not o.active:
                continue
            events = self.conn.execute("SELECT COUNT(*) FROM audit_log WHERE project_id=? AND LOWER(actor)=LOWER(?)",
                                       (project_id, o.name)).fetchone()[0]
            if o.role == "owner":
                role, why = "admin", "studio owner (membership administration is separate; admin lets them manage this project)"
            elif o.role == "approver":
                role, why = "reviewer", "approver: reviews and approves"
            elif o.role == "operator":
                role, why = ("operator", f"{events} recorded action(s) in this project") if events else \
                    ("viewer", "operator with no recorded activity in this project: read-only unless you promote them")
            else:
                role, why = "viewer", "viewer"
            out.append({"operator": o.name, "global_role": o.role, "activity_events": events,
                        "recommended_role": role, "reason": why, "already_member": self.role_of(project_id, o.name)})
        return sorted(out, key=lambda r: (-r["activity_events"], r["operator"].lower()))

    def transition_report(self, project_id: int) -> dict:
        """What switching a project from 'open' to 'members' would do (read-only): who keeps access, who loses it."""
        mode = self.access_mode(project_id)
        name = self.conn.execute("SELECT name FROM projects WHERE id=?", (project_id,)).fetchone()[0]
        members = {m.operator.lower(): m.role for m in self.members(project_id)}
        operators = [o for o in self.identity.list_operators() if o.active]
        agents = [r[0] for r in self.conn.execute(
            "SELECT DISTINCT assignee_agent_id FROM tasks WHERE project_id=? AND assignee_agent_id IS NOT NULL "
            "AND archived_at IS NULL AND status NOT IN ('completed','cancelled')", (project_id,))]
        task_rows = self.conn.execute(
            "SELECT assignee_agent_id, COUNT(*) c, SUM(status NOT IN ('completed','cancelled')) o FROM tasks WHERE project_id=? "
            "AND archived_at IS NULL GROUP BY assignee_agent_id", (project_id,)).fetchall()
        count = lambda sql: self.conn.execute(sql, (project_id,)).fetchone()[0]       # noqa: E731
        return {"project_id": project_id, "name": name, "mode": mode,
                "inventory": {"tasks": sum(r["c"] for r in task_rows), "open_tasks": sum(r["o"] or 0 for r in task_rows),
                              "tasks_by_agent": {r["assignee_agent_id"] or "(unassigned)": r["c"] for r in task_rows},
                              "memory_entries": count("SELECT COUNT(*) FROM memory_entries WHERE project_id=?"),
                              "workflow_runs": count("SELECT COUNT(*) FROM workflow_runs WHERE project_id=?"),
                              "audit_events": count("SELECT COUNT(*) FROM audit_log WHERE project_id=?")},
                "recommendations": self.recommend_members(project_id),
                "members": {o.name: members[o.name.lower()] for o in operators if o.name.lower() in members},
                "would_lose_access": sorted(o.name for o in operators if o.name.lower() not in members),
                "studio_owners_without_membership": sorted(o.name for o in operators
                                                           if o.role == "owner" and o.name.lower() not in members),
                "agents_with_open_tasks": sorted(agents),
                "note": "In members mode only listed members act on the project; studio owners can still administer membership."}

    def transition_to_members(self, project_id: int, principal, members: Optional[dict] = None, *,
                              confirm: bool = False) -> dict:
        """Administrative transition of a legacy 'open' project to 'members'. Needs a project owner or the studio owner.
        Without `confirm=True` it is a dry run (a report, nothing changes). With it, the given {operator: role} members are added
        and the mode is switched in ONE transaction (all or nothing); the caller becomes an owner if the project has none."""
        p = self.identity.require_human(principal, Permission.OPERATE)
        if p.role != "owner" and self.role_of(project_id, p.id) != "owner":
            self._deny(p, project_id, "the transition to members-only needs a project owner or the studio owner")
        report = self.transition_report(project_id)
        if report["mode"] != "open":
            raise ValidationFailed(f"project {project_id} is already members-only")
        plan = {str(k): str(v) for k, v in (members or {}).items()}
        for operator, role in plan.items():
            if role not in ROLES:
                raise ValidationFailed(f"role must be one of {ROLES}")
            self._active_operator(operator)
        if not confirm:
            return {**report, "applied": False, "proposed_members": plan}
        try:
            with transaction(self.conn):
                for operator, role in plan.items():
                    if self.role_of(project_id, operator) is None:
                        self.add_member(project_id, operator, role, p)
                self.set_access_mode(project_id, "members", p)
                if self.audit:
                    self.audit.log(p, "project.transition_to_members", "project", str(project_id), category="governance",
                                   project_id=project_id, details={"members_added": sorted(plan),
                                                                   "lost_access": report["would_lose_access"]})
        except Exception as e:
            # everything above rolled back; the failed attempt itself is recorded (and the project stays open)
            if self.audit:
                self.audit.log(p, "project.transition_failed", "project", str(project_id), category="governance",
                               project_id=project_id, result="failure",
                               details={"error": type(e).__name__, "reason": str(e)[:200], "planned_members": sorted(plan)})
            raise
        return {**self.transition_report(project_id), "applied": True, "proposed_members": plan}

    def set_access_mode(self, project_id: int, mode: str, principal) -> str:
        """Switch between 'open' and 'members'. Needs a project owner (or the global studio owner). Switching to
        'members' makes the caller an owner if the project has none, so nobody is locked out."""
        if mode not in ("open", "members"):
            raise ValidationFailed("mode must be 'open' or 'members'")
        p = self.identity.require_human(principal, Permission.OPERATE)
        if p.role != "owner" and self.role_of(project_id, p.id) != "owner":
            self._deny(p, project_id, "changing the access mode needs a project owner or the studio owner")
        old = self.access_mode(project_id)
        with transaction(self.conn):
            self.conn.execute("UPDATE projects SET access_mode=? WHERE id=?", (mode, project_id))
            if mode == "members" and self._owner_count(project_id) == 0:
                self.conn.execute("INSERT OR REPLACE INTO project_members (project_id,operator,role,added_by,added_at) "
                                  "VALUES (?,?,?,?,?)", (project_id, p.id, "owner", p.id, utcnow_iso()))
                self._event(project_id, p.id, "added", None, "owner", p.id)
            self._event(project_id, "*", "access_mode_changed", old, mode, p.id)
            if self.audit:
                self.audit.log(p, "project.access_mode_changed", "project", str(project_id), category="governance",
                               project_id=project_id, details={"from": old, "to": mode})
        return mode
