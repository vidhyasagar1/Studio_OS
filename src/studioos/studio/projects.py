"""Project profile, milestones and execution mode. Validated service-layer operations (the dashboard calls these)."""
from __future__ import annotations

import sqlite3
from datetime import date
from typing import Optional

from pydantic import BaseModel

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import ConflictError, PermissionDenied, ValidationFailed
from ..core.identity import Permission

STAGES = ("research", "creative", "design", "narrative", "technical", "planning", "production", "qa", "release",
          "publishing_review", "live")
MODES = ("planning_only", "supervised", "bounded_local")
MILESTONE_STATUSES = ("planned", "in_progress", "done", "missed")
MAX_TEXT = 2000


class Milestone(BaseModel):
    id: int
    project_id: int
    name: str
    due_date: Optional[str] = None
    status: str
    created_by: str
    created_at: str


class ProjectService:
    policy = None

    def _gate(self, cap: str, principal, project_id: int):
        """Project capability check through the central policy engine (default deny, audited)."""
        if self.policy is None:
            raise PermissionDenied("policy engine is not configured: refusing the action")
        return self.policy.enforce("production", cap, principal=principal, project_id=project_id)
    def __init__(self, conn: sqlite3.Connection, tasks, identity, audit=None):
        self.conn, self.tasks, self.identity, self.audit = conn, tasks, identity, audit

    def create_project(self, name: str, description: str, principal, genre: str = ""):
        """Product path for new projects: members-only from the start, the creator becomes project owner."""
        p = self.identity.require_human(principal, Permission.OPERATE)
        proj = self.tasks.create_project(name, description, actor=p)
        if genre:
            self.conn.execute("UPDATE projects SET genre=? WHERE id=?", (genre.strip()[:MAX_TEXT], proj.id))
        self.access.bootstrap(proj.id, p)
        return self.tasks.get_project(proj.id)

    access = None            # ProjectAccess, injected by the orchestrator

    def update_profile(self, project_id: int, principal, **fields):
        """Edit description/genre/platform/engine/stage/name. Verified human (operate); every value validated."""
        p = self.identity.require_human(principal, Permission.OPERATE)
        proj = self.tasks.get_project(project_id)
        self._gate("operate", p, project_id)
        allowed = {"name", "description", "genre", "platform", "engine", "production_stage"}
        bad = set(fields) - allowed
        if bad:
            raise ValidationFailed(f"cannot edit: {sorted(bad)}")
        clean = {}
        for k, v in fields.items():
            if not isinstance(v, str):
                raise ValidationFailed(f"{k} must be text")
            v = v.strip()
            if len(v) > MAX_TEXT or (k == "name" and not v):
                raise ValidationFailed(f"{k} is empty or too long")
            if k == "production_stage" and v not in STAGES:
                raise ValidationFailed(f"production_stage must be one of {STAGES}")
            clean[k] = v
        if not clean:
            return proj
        sets = ", ".join(f"{k}=?" for k in clean)
        try:
            with transaction(self.conn):
                self.conn.execute(f"UPDATE projects SET {sets} WHERE id=?", [*clean.values(), project_id])
                if self.audit:
                    self.audit.log(p, "project.updated", "project", str(project_id), category="project",
                                   project_id=project_id, details={"fields": sorted(clean)})
        except sqlite3.IntegrityError:
            raise ConflictError("a project with that name already exists") from None
        return self.tasks.get_project(project_id)

    def set_execution_mode(self, project_id: int, mode: str, principal):
        """planning_only is always available to operators. supervised/bounded_local widen capability and need an
        owner (change_governance). There is no unrestricted mode."""
        if mode not in MODES:
            raise ValidationFailed(f"mode must be one of {MODES} (there is no unrestricted mode)")
        proj = self.tasks.get_project(project_id)
        perm = Permission.OPERATE if mode == "planning_only" else Permission.CHANGE_GOVERNANCE
        p = self.identity.require_human(principal, perm)
        self._gate("admin", p, project_id)
        with transaction(self.conn):
            self.conn.execute("UPDATE projects SET execution_mode=? WHERE id=?", (mode, project_id))
            if self.audit:
                self.audit.log(p, "project.execution_mode_changed", "project", str(project_id), category="governance",
                               project_id=project_id, details={"from": proj.execution_mode, "to": mode})
        return self.tasks.get_project(project_id)

    def add_milestone(self, project_id: int, name: str, principal, due_date: Optional[str] = None) -> Milestone:
        p = self.identity.require_human(principal, Permission.OPERATE)
        self.tasks.get_project(project_id)
        self._gate("operate", p, project_id)
        if not name.strip() or len(name) > 200:
            raise ValidationFailed("milestone name is required (max 200 characters)")
        if due_date:
            try:
                date.fromisoformat(due_date)
            except ValueError:
                raise ValidationFailed("due date must be YYYY-MM-DD") from None
        try:
            with transaction(self.conn):
                cur = self.conn.execute(
                    "INSERT INTO project_milestones (project_id,name,due_date,created_by,created_at) VALUES (?,?,?,?,?)",
                    (project_id, name.strip(), due_date or None, p.id, utcnow_iso()))
                if self.audit:
                    self.audit.log(p, "milestone.created", "project", str(project_id), category="project",
                                   project_id=project_id, details={"name": name.strip()})
        except sqlite3.IntegrityError:
            raise ConflictError("milestone already exists in this project") from None
        return self._ms(cur.lastrowid)

    def _ms(self, mid: int) -> Milestone:
        return Milestone(**dict(self.conn.execute("SELECT * FROM project_milestones WHERE id=?", (mid,)).fetchone()))

    def set_milestone_status(self, milestone_id: int, status: str, principal) -> Milestone:
        p = self.identity.require_human(principal, Permission.OPERATE)
        if status not in MILESTONE_STATUSES:
            raise ValidationFailed(f"status must be one of {MILESTONE_STATUSES}")
        m = self._ms(milestone_id)
        self._gate("operate", p, m.project_id)
        with transaction(self.conn):
            self.conn.execute("UPDATE project_milestones SET status=? WHERE id=?", (status, milestone_id))
            if self.audit:
                self.audit.log(p, "milestone.status", "project", str(m.project_id), category="project",
                               project_id=m.project_id, details={"name": m.name, "status": status})
        return self._ms(milestone_id)

    def milestones(self, project_id: int) -> list[Milestone]:
        return [Milestone(**dict(r)) for r in self.conn.execute(
            "SELECT * FROM project_milestones WHERE project_id=? ORDER BY COALESCE(due_date,'9999'), id", (project_id,))]
