"""Release preparation foundation (Steam). Records plans, checklists, evidence and approvals. It NEVER publishes:
there is no Steam/account/API access, and `publish()` is refused by policy. The highest state, 'approved_for_publish',
only means a human approved; any publishing happens manually, outside StudioOS."""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Optional

from pydantic import BaseModel

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import ConflictError, NotFoundError, PermissionDenied, ValidationFailed
from ..core.identity import Permission
from ..core.models import ActionCategory
from .quality import PREREQ_GATES

CHECKLIST_ITEMS = {
    "version_information": "Version number and changelog written",
    "store_page_checklist": "Store page text, tags and capsule art checklist complete",
    "marketing_assets": "Screenshots, trailer and key art checklist complete",
    "pricing_proposal": "Pricing proposal reviewed",
    "localization_status": "Localization status documented",
    "compliance_review": "Compliance and rating review complete",
    "qa_signoff": "QA sign-off recorded",
}
HUMAN_VERIFIED_ITEMS = {"qa_signoff", "compliance_review"}      # need verify_results, not just operate
_VERSION = re.compile(r"^\d+\.\d+\.\d+(?:[-+][\w.]+)?$")


class ReleasePlan(BaseModel):
    id: int
    project_id: int
    version: str
    status: str
    checklist: dict
    build_run_id: Optional[int] = None
    approval_id: Optional[int] = None
    created_by: str
    created_at: str
    updated_at: str


class ReleaseService:

    def _gate(self, cap: str, principal, project_id: int):
        """Project capability check through the central policy engine (default deny, audited)."""
        if self.policy is None:
            raise PermissionDenied("policy engine is not configured: refusing the action")
        return self.policy.enforce("production", cap, principal=principal, project_id=project_id)
    def __init__(self, conn: sqlite3.Connection, tasks, identity, approvals, quality, policy=None, audit=None):
        self.conn, self.tasks, self.identity, self.approvals = conn, tasks, identity, approvals
        self.quality, self.policy, self.audit = quality, policy, audit

    def get(self, plan_id: int) -> ReleasePlan:
        r = self.conn.execute("SELECT * FROM release_plans WHERE id=?", (plan_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"release plan {plan_id} not found")
        d = dict(r)
        d["checklist"] = json.loads(d["checklist"])
        return ReleasePlan(**d)

    def list(self, project_id: int) -> list[ReleasePlan]:
        return [self.get(r[0]) for r in self.conn.execute(
            "SELECT id FROM release_plans WHERE project_id=? ORDER BY id", (project_id,))]

    def _audit(self, who, action, project_id, details, result="success"):
        if self.audit:
            self.audit.log(who, action, "project", str(project_id), category="release", project_id=project_id,
                           details=details, result=result)

    def create(self, project_id: int, version: str, principal) -> ReleasePlan:
        p = self.identity.require_human(principal, Permission.OPERATE)
        if self.policy:
            self.policy.enforce("release", "prepare", principal=p, project_id=project_id)
        self.tasks.get_project(project_id)
        if not _VERSION.match(version.strip()):
            raise ValidationFailed("version must look like 1.0.0 (optionally -rc1)")
        checklist = {k: {"label": v, "done": False, "note": "", "by": ""} for k, v in CHECKLIST_ITEMS.items()}
        try:
            with transaction(self.conn):
                cur = self.conn.execute(
                    "INSERT INTO release_plans (project_id,version,checklist,created_by,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (project_id, version.strip(), json.dumps(checklist), p.id, utcnow_iso(), utcnow_iso()))
                self._audit(p, "release.plan_created", project_id, {"version": version.strip()})
        except sqlite3.IntegrityError:
            raise ConflictError(f"release {version.strip()} already has a plan in this project") from None
        return self.get(cur.lastrowid)

    def _editable(self, plan_id: int) -> ReleasePlan:
        plan = self.get(plan_id)
        if plan.status in ("approved_for_publish", "rejected"):
            raise ValidationFailed(f"plan is '{plan.status}' and can no longer be changed")
        return plan

    def set_item(self, plan_id: int, key: str, done: bool, principal, note: str = "") -> ReleasePlan:
        plan = self._editable(plan_id)
        if key not in plan.checklist:
            raise ValidationFailed(f"unknown checklist item '{key}'")
        p = self.identity.require_human(principal, Permission.VERIFY_RESULTS if key in HUMAN_VERIFIED_ITEMS
                                        else Permission.OPERATE)
        self._gate("review" if key in HUMAN_VERIFIED_ITEMS else "operate", p, plan.project_id)
        plan.checklist[key].update(done=bool(done), note=note, by=p.id)
        status = "draft" if plan.status == "candidate" else plan.status      # a changed checklist voids candidacy
        with transaction(self.conn):
            self.conn.execute("UPDATE release_plans SET checklist=?, status=?, updated_at=? WHERE id=?",
                              (json.dumps(plan.checklist), status, utcnow_iso(), plan_id))
            self._audit(p, "release.checklist_item", plan.project_id, {"item": key, "done": bool(done)})
        return self.get(plan_id)

    def attach_build(self, plan_id: int, run_id: int, principal) -> ReleasePlan:
        plan = self._editable(plan_id)
        p = self.identity.require_human(principal, Permission.OPERATE)
        self._gate("operate", p, plan.project_id)
        run = self.conn.execute("SELECT * FROM unity_runs WHERE id=?", (run_id,)).fetchone()
        if run is None or run["kind"] != "build":
            raise ValidationFailed("a Unity build run is required")
        if run["project_id"] != plan.project_id:
            raise PermissionDenied("that build belongs to a different project")
        if run["status"] != "succeeded":
            raise ValidationFailed(f"build run is '{run['status']}', not succeeded")
        with transaction(self.conn):
            self.conn.execute("UPDATE release_plans SET build_run_id=?, updated_at=? WHERE id=?",
                              (run_id, utcnow_iso(), plan_id))
            self._audit(p, "release.build_attached", plan.project_id, {"run_id": run_id})
        return self.get(plan_id)

    def readiness(self, plan_id: int) -> dict:
        """Objective assessment listing every blocker. Changes nothing."""
        plan = self.get(plan_id)
        blockers = [f"checklist: {v['label']}" for v in plan.checklist.values() if not v["done"]]
        if plan.build_run_id is None:
            blockers.append("no verified successful build attached")
        for g in PREREQ_GATES:
            if self.quality.get(plan.project_id, g).status != "passed":
                blockers.append(f"quality gate '{g}' has not passed")
        unaccepted = self.conn.execute(
            """SELECT COUNT(*) FROM tasks t JOIN deliverables d ON d.task_id=t.id
               WHERE t.project_id=? AND t.status='completed' AND d.status!='approved'""",
            (plan.project_id,)).fetchone()[0]
        if unaccepted:
            blockers.append(f"{unaccepted} completed task(s) have deliverables that are not approved")
        return {"ready": not blockers, "blockers": blockers, "status": plan.status}

    def mark_candidate(self, plan_id: int, principal) -> ReleasePlan:
        plan = self._editable(plan_id)
        p = self.identity.require_human(principal, Permission.OPERATE)
        if self.policy:
            self.policy.enforce("release", "mark_candidate", principal=p, project_id=plan.project_id)
        r = self.readiness(plan_id)
        if not r["ready"]:
            self._audit(p, "release.candidate_refused", plan.project_id, {"blockers": r["blockers"]}, result="denied")
            raise ValidationFailed("not ready for release candidate: " + "; ".join(r["blockers"][:6]))
        with transaction(self.conn):
            self.conn.execute("UPDATE release_plans SET status='candidate', updated_at=? WHERE id=?",
                              (utcnow_iso(), plan_id))
            self._audit(p, "release.candidate", plan.project_id, {"version": plan.version})
        return self.get(plan_id)

    def request_release_approval(self, plan_id: int, principal) -> int:
        """File a PRODUCTION_RELEASE approval request with evidence. A human approver decides it elsewhere."""
        plan = self.get(plan_id)
        p = self.identity.require_human(principal, Permission.OPERATE)
        self._gate("operate", p, plan.project_id)
        if plan.status != "candidate":
            raise ValidationFailed("only a release candidate can be put forward for approval")
        evidence = [f"build run {plan.build_run_id}", "quality gates: design, technical, build, QA passed",
                    "release checklist complete"]
        ap = self.approvals.request(ActionCategory.PRODUCTION_RELEASE, f"Release {plan.version}", p,
                                    details=f"Release candidate {plan.version} for project {plan.project_id}",
                                    project_id=plan.project_id, evidence=evidence)
        with transaction(self.conn):
            self.conn.execute("UPDATE release_plans SET approval_id=?, updated_at=? WHERE id=?",
                              (ap.id, utcnow_iso(), plan_id))
            self._audit(p, "release.approval_requested", plan.project_id, {"approval_id": ap.id})
        return ap.id

    def clear_for_publish(self, plan_id: int, principal) -> ReleasePlan:
        """Consumes the human-approved production_release approval. Result 'approved_for_publish' records that a
        human approved; StudioOS still publishes nothing."""
        plan = self.get(plan_id)
        p = self.identity.require_human(principal, Permission.APPROVE_REQUESTS)
        self._gate("review", p, plan.project_id)
        if plan.status != "candidate" or plan.approval_id is None:
            raise ValidationFailed("needs a release candidate with a filed approval request")
        ready = self.readiness(plan_id)
        if not ready["ready"]:
            raise ValidationFailed("release is no longer ready: " + "; ".join(ready["blockers"][:4]))
        self.approvals.consume(plan.approval_id, ActionCategory.PRODUCTION_RELEASE, project_id=plan.project_id)
        with transaction(self.conn):
            self.conn.execute("UPDATE release_plans SET status='approved_for_publish', updated_at=? WHERE id=?",
                              (utcnow_iso(), plan_id))
            self._audit(p, "release.approved_for_publish", plan.project_id, {"version": plan.version})
        return self.get(plan_id)

    def publish(self, plan_id: int, principal):
        """Not implemented on purpose. Always refused by policy."""
        plan = self.get(plan_id)
        if self.policy is None:
            raise PermissionDenied("publishing is not implemented")
        self.policy.enforce("publishing", "publish", principal=principal, project_id=plan.project_id,
                            resource=f"release:{plan_id}")
        raise PermissionDenied("publishing is not implemented")
