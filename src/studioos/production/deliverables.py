"""Versioned deliverables with a review history. Approved content is never replaced silently: changing it needs a
human-requested revision, which creates a NEW version and a new review cycle. Agents may draft and submit;
only a verified human reviewer can approve, request revision or reject."""
from __future__ import annotations

import hashlib
import sqlite3
from typing import Optional

from pydantic import BaseModel

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import ConflictError, NotFoundError, PermissionDenied, ValidationFailed
from ..core.identity import ROLE_PERMISSIONS, Permission, Principal, PrincipalType, actor_name

TYPES = ("research_report", "game_design_document", "technical_design_document", "character_specification",
         "worldbuilding_document", "asset_brief", "code_proposal", "qa_report", "build_report", "release_checklist",
         "other")
STATUSES = ("draft", "in_review", "revision", "approved", "rejected")
MAX_CONTENT = 2_000_000


class Deliverable(BaseModel):
    id: int
    project_id: int
    task_id: Optional[int] = None
    agent_id: str = ""
    type: str
    title: str
    status: str
    current_version: int
    approved_version: Optional[int] = None
    created_by: str
    created_at: str
    updated_at: str


class DeliverableVersion(BaseModel):
    id: int
    deliverable_id: int
    version: int
    location: str = ""
    content: str = ""
    content_hash: str
    author: str
    author_type: str
    created_at: str


class DeliverableService:
    policy = None

    def _gate(self, cap: str, principal, project_id: int):
        """Project capability check through the central policy engine (default deny, audited)."""
        if self.policy is None:
            raise PermissionDenied("policy engine is not configured: refusing the action")
        return self.policy.enforce("production", cap, principal=principal, project_id=project_id)
    def __init__(self, conn: sqlite3.Connection, tasks, identity, audit=None, agents=None):
        self.conn, self.tasks, self.identity, self.audit, self.agents = conn, tasks, identity, audit, agents

    def _who(self, actor) -> tuple[str, str, object]:
        """(name, author_type, audit actor). Principals are verified; plain strings are 'user' labels only."""
        if isinstance(actor, Principal):
            p = self.identity.verify(actor)
            return p.id, {"human": "user", "agent": "agent", "system": "system"}[p.type.value], p
        return actor_name(actor), "user", actor

    def get(self, deliverable_id: int) -> Deliverable:
        r = self.conn.execute("SELECT * FROM deliverables WHERE id=?", (deliverable_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"deliverable {deliverable_id} not found")
        return Deliverable(**{k: r[k] for k in Deliverable.model_fields})

    def list(self, project_id: int, status: Optional[str] = None, type: Optional[str] = None) -> list[Deliverable]:
        q, a = "SELECT id FROM deliverables WHERE project_id=?", [project_id]
        for col, v in (("status", status), ("type", type)):
            if v:
                q, a = q + f" AND {col}=?", a + [v]
        return [self.get(r[0]) for r in self.conn.execute(q + " ORDER BY id", a)]

    def versions(self, deliverable_id: int) -> list[DeliverableVersion]:
        return [DeliverableVersion(**dict(r)) for r in self.conn.execute(
            "SELECT * FROM deliverable_versions WHERE deliverable_id=? ORDER BY version", (deliverable_id,))]

    def reviews(self, deliverable_id: int) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM deliverable_reviews WHERE deliverable_id=? ORDER BY id", (deliverable_id,))]

    def _add_version(self, d_id: int, version: int, content: str, location: str, name, atype) -> None:
        if len(content) > MAX_CONTENT:
            raise ValidationFailed("deliverable content is too large")
        self.conn.execute(
            """INSERT INTO deliverable_versions (deliverable_id,version,location,content,content_hash,author,author_type,
               created_at) VALUES (?,?,?,?,?,?,?,?)""",
            (d_id, version, location, content, hashlib.sha256(content.encode("utf-8")).hexdigest(), name, atype,
             utcnow_iso()))

    def create(self, project_id: int, type: str, title: str, actor, content: str = "", location: str = "",
               task_id: Optional[int] = None) -> Deliverable:
        self.tasks.get_project(project_id)
        self._gate("contribute", actor, project_id)
        if type not in TYPES:
            raise ValidationFailed(f"type must be one of {TYPES}")
        if not title.strip() or len(title) > 200:
            raise ValidationFailed("title is required (max 200 characters)")
        if not content.strip() and not location.strip():
            raise ValidationFailed("a deliverable needs content or a location")
        name, atype, aud = self._who(actor)
        agent_id = self.identity.require_agent(aud) if isinstance(aud, Principal) and aud.type is PrincipalType.AGENT else ""
        if task_id is not None and self.tasks.get_task(task_id).project_id != project_id:
            raise PermissionDenied("task belongs to a different project (no cross-project links)")
        try:
            with transaction(self.conn):
                cur = self.conn.execute(
                    """INSERT INTO deliverables (project_id,task_id,agent_id,type,title,created_by,created_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (project_id, task_id, agent_id, type, title.strip(), name, utcnow_iso(), utcnow_iso()))
                self._add_version(cur.lastrowid, 1, content, location, name, atype)
                if self.audit:
                    self.audit.log(aud, "deliverable.created", "deliverable", str(cur.lastrowid),
                                   category="production", project_id=project_id,
                                   details={"type": type, "task_id": task_id})
        except sqlite3.IntegrityError:
            raise ConflictError(f"a '{type}' deliverable titled '{title.strip()}' already exists in this project; "
                                "add a new version instead") from None
        return self.get(cur.lastrowid)

    def new_version(self, deliverable_id: int, actor, content: str = "", location: str = "") -> Deliverable:
        d = self.get(deliverable_id)
        self._gate("contribute", actor, d.project_id)
        if d.status not in ("draft", "revision"):
            raise ValidationFailed(f"cannot add a version while the deliverable is '{d.status}'"
                                   + ("; a human must request a revision first" if d.status == "approved" else ""))
        if not content.strip() and not location.strip():
            raise ValidationFailed("a version needs content or a location")
        name, atype, aud = self._who(actor)
        v = d.current_version + 1
        with transaction(self.conn):
            self._add_version(deliverable_id, v, content, location, name, atype)
            self.conn.execute("UPDATE deliverables SET current_version=?, status='draft', updated_at=? WHERE id=?",
                              (v, utcnow_iso(), deliverable_id))
            if self.audit:
                self.audit.log(aud, "deliverable.version_added", "deliverable", str(deliverable_id),
                               category="production", project_id=d.project_id, details={"version": v})
        return self.get(deliverable_id)

    def submit(self, deliverable_id: int, actor, note: str = "") -> Deliverable:
        d = self.get(deliverable_id)
        self._gate("contribute", actor, d.project_id)
        if d.status != "draft":
            raise ValidationFailed(f"only a draft can be submitted (status is '{d.status}')")
        name, _, aud = self._who(actor)
        self._record(d, "in_review", "submitted", name, note, aud)
        return self.get(deliverable_id)

    def review(self, deliverable_id: int, decision: str, principal, note: str = "") -> Deliverable:
        """approved | revision_requested | rejected. Verified human with review_tasks only."""
        if decision not in ("approved", "revision_requested", "rejected"):
            raise ValidationFailed("decision must be approved, revision_requested or rejected")
        p = self.identity.require_human(principal, Permission.REVIEW_TASKS)
        d = self.get(deliverable_id)
        self._gate("review", p, d.project_id)
        if d.status != "in_review":
            raise ValidationFailed(f"deliverable is '{d.status}', not in review")
        if decision != "approved" and not note.strip():
            raise ValidationFailed("a note is required when requesting revision or rejecting")
        new = {"approved": "approved", "revision_requested": "revision", "rejected": "rejected"}[decision]
        self_reviewed = decision == "approved" and self._check_separation_of_duties(d, p)
        self._record(d, new, decision, p.id, note, p, self_reviewed=self_reviewed)
        return self.get(deliverable_id)

    def _involved(self, d: Deliverable) -> set[str]:
        """Who wrote the current version and who submitted it: the people who must not approve their own work."""
        names = {r[0] for r in self.conn.execute(
            "SELECT author FROM deliverable_versions WHERE deliverable_id=? AND version=?", (d.id, d.current_version))}
        names |= {r[0] for r in self.conn.execute(
            "SELECT reviewer FROM deliverable_reviews WHERE deliverable_id=? AND version=? AND decision='submitted'",
            (d.id, d.current_version))}
        return {n.strip().lower() for n in names if n}

    def _eligible_other_reviewers(self, d: Deliverable, reviewer: Principal) -> list[str]:
        """Other active humans who could review THIS project's deliverable: review_tasks permission and, in a members-only
        project, a project role that carries the review capability."""
        from ..governance.project_access import ROLE_CAPS
        access = getattr(self.policy, "access", None)
        out = []
        for o in self.identity.list_operators():
            if not o.active or o.name.lower() == reviewer.id.lower() or Permission.REVIEW_TASKS.value not in ROLE_PERMISSIONS[o.role]:
                continue
            if access is not None and access.access_mode(d.project_id) == "members":
                role = access.role_of(d.project_id, o.name)
                if role is None or "review" not in ROLE_CAPS[role]:
                    continue
            out.append(o.name)
        return out

    def _check_separation_of_duties(self, d: Deliverable, reviewer: Principal) -> bool:
        """An author or submitter may not approve their own deliverable while another eligible reviewer exists (the same rule as for
        approvals). A one-person studio is not blocked: the approval is allowed and recorded as self-reviewed. Returns True then."""
        if reviewer.id.strip().lower() not in self._involved(d):
            return False
        if self._eligible_other_reviewers(d, reviewer):
            if self.audit:
                self.audit.log(reviewer, "deliverable.self_approval_denied", "deliverable", str(d.id), category="production",
                               project_id=d.project_id, result="denied", details={"version": d.current_version})
            raise PermissionDenied("separation of duties: the author or submitter of a deliverable cannot approve it while another "
                                   "eligible reviewer exists")
        return True

    def request_revision_of_approved(self, deliverable_id: int, principal, reason: str) -> Deliverable:
        """The only way to change approved content: a human re-opens it (the approved version stays on record)."""
        p = self.identity.require_human(principal, Permission.REVIEW_TASKS)
        d = self.get(deliverable_id)
        self._gate("review", p, d.project_id)
        if d.status != "approved":
            raise ValidationFailed("only an approved deliverable needs this")
        if not reason.strip():
            raise ValidationFailed("a reason is required")
        self._record(d, "revision", "revision_requested", p.id, reason, p)
        return self.get(deliverable_id)

    def _record(self, d: Deliverable, new_status: str, decision: str, reviewer: str, note: str, aud, self_reviewed: bool = False) -> None:
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE deliverables SET status=?, approved_version=CASE WHEN ?='approved' THEN current_version "
                "ELSE approved_version END, updated_at=? WHERE id=?",
                (new_status, new_status, utcnow_iso(), d.id))
            self.conn.execute(
                "INSERT INTO deliverable_reviews (deliverable_id,version,decision,reviewer,note,created_at) VALUES (?,?,?,?,?,?)",
                (d.id, d.current_version, decision, reviewer, note, utcnow_iso()))
            if self.audit:
                self.audit.log(aud, f"deliverable.{decision}", "deliverable", str(d.id), category="production",
                               project_id=d.project_id,
                               details={"version": d.current_version, **({"self_reviewed": True} if self_reviewed else {})})

    def unaccepted_completed_tasks(self, project_id: int) -> list[dict]:
        """Task completion is not quality approval: completed tasks whose linked deliverables are not approved."""
        return [{"task_id": r["id"], "task": r["title"], "deliverable_id": r["d_id"], "deliverable_status": r["status"]}
                for r in self.conn.execute(
                    """SELECT t.id, t.title, d.id AS d_id, d.status FROM tasks t JOIN deliverables d ON d.task_id=t.id
                       WHERE t.project_id=? AND t.status='completed' AND d.status!='approved'""", (project_id,))]
