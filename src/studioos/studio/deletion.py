"""Governed deletion: projects, tasks, release plans, milestones and the owner-only workspace reset.

Design (see docs/SECURITY.md 6i):

* Authorization is enforced HERE, in the backend, from a verified `Principal` (never from a name or a UI flag). The target's project
  is read from the database, never taken from the caller, so a forged id cannot reach another project.
* Deletion is a PURGE plus, where history still points at the record, a TOMBSTONE. The database refuses to delete append-only history
  (financial ledger, approvals, memory versions, task comments, scheduler decisions, deliverable versions, the audit log ...) by
  trigger, and a row that such history references cannot be removed without weakening that guarantee. So a project or task is
  deleted outright when nothing references it, and otherwise it is scrubbed (name, text, members) and hidden everywhere; the
  history stays intact and the audit log records who did it, when and why. Nothing here ever touches a file on disk.
* Every operation is one transaction: any failure rolls everything back. A `preview` runs the real purge and rolls it back, so the
  inventory a person confirms is exactly what would happen.
* Mutable records an entity owns (dependencies, history, finished executions, milestones, registrations ...) go with it.
  Unfinished work blocks deletion (running workflows/executions/runs, in-progress tasks, dependents).
"""
from __future__ import annotations

import sqlite3
from typing import Any, Optional

from ..core.database import transaction
from ..core.exceptions import ConflictError, PermissionDenied, ValidationFailed
from ..core.identity import Permission

CONFIRM_RESET = "RESET WORKSPACE"
ACTIVE_RUN_STATES = ("running", "paused")
OPEN_EXECUTION_STATES = ("scheduled", "awaiting_human")

# Tables whose rows belong to ONE project and have no append-only children: always removed with it (children first).
PROJECT_OWNED = (
    ("memory_conflicts", "memory conflicts"), ("quality_gates", "quality gates"), ("release_plans", "release plans"),
    ("project_milestones", "milestones"), ("project_assets", "asset records"), ("unity_test_runs", "Unity test records"),
    ("unity_builds", "Unity build records"), ("unity_projects", "Unity registrations"), ("usage_records", "usage records"),
    ("checkpoints", "checkpoints"), ("project_members", "memberships"),
)
# Append-only history that keeps pointing at the project (never deleted; reported as retained).
PROJECT_HISTORY = (
    ("approvals", "approvals"), ("budget_entries", "budget entries"), ("budget_allocations", "budget allocations"),
    ("budget_reservations", "budget reservations"), ("budget_rejections", "budget rejections"),
    ("memory_entries", "memory entries"), ("deliverables", "deliverables"), ("scheduler_decisions", "scheduler decisions"),
    ("unity_runs", "Unity runs"), ("agent_messages", "agent messages"), ("director_plans", "director plans"),
    ("project_member_events", "membership history"), ("project_provider_permissions", "provider grants"),
    ("provider_activations", "provider activations"), ("workflow_runs", "workflow runs"),
)
TASK_OWNED = (("task_dependencies", "dependencies"), ("task_deliverables", "attached deliverables"), ("task_failures", "failure records"),
              ("task_history", "status history"), ("executions", "executions"))


class _Rollback(Exception):
    """Raised on purpose to undo a preview."""


def _count(conn, sql: str, args=()) -> int:
    return conn.execute(sql, args).fetchone()[0]


class DeletionService:
    def __init__(self, conn: sqlite3.Connection, tasks, identity, policy, access, audit=None, backups=None):
        self.conn, self.tasks, self.identity, self.policy, self.access = conn, tasks, identity, policy, access
        self.audit, self.backups = audit, backups

    # ------------------------------------------------------------------ plumbing
    def _log(self, who, action: str, kind: str, entity_id, project_id, result: str = "success", **details) -> None:
        if self.audit:
            self.audit.log(who, action, kind, str(entity_id), category="deletion", project_id=project_id, result=result, details=details)

    def _refuse(self, who, action: str, kind: str, entity_id, project_id, message: str, exc=ConflictError, **details):
        self._log(who, action, kind, entity_id, project_id, result="denied", reason=message[:300], **details)
        raise exc(message)

    @staticmethod
    def _reason(reason: Any) -> str:
        if not isinstance(reason, str) or len(reason.strip()) < 3 or len(reason) > 500:
            raise ValidationFailed("a reason of 3 to 500 characters is required")
        return reason.strip()

    def _project_row(self, project_id: int):
        r = self.conn.execute("SELECT * FROM projects WHERE id=? AND deleted_at IS NULL", (project_id,)).fetchone()
        if r is None:
            from ..core.exceptions import NotFoundError
            raise NotFoundError(f"project {project_id} not found")
        return r

    def _authorize_project(self, principal, project_id: int):
        """Project admin/owner (members-only) with the global operate permission; a legacy OPEN project, where membership gives no
        protection, additionally needs the studio owner's governance permission. Denials are audited by the access engine."""
        who = self.identity.require_human(principal, Permission.OPERATE)
        row = self._project_row(project_id)
        self.policy.authorize("project.delete", who, project_id, resource=str(project_id))
        if row["access_mode"] == "open":
            self.identity.require_human(who, Permission.CHANGE_GOVERNANCE)
        return who, row

    # ------------------------------------------------------------------ blockers
    def project_blockers(self, project_id: int) -> list[str]:
        c, p = self.conn, (project_id,)
        out = []
        n = _count(c, "SELECT COUNT(*) FROM workflow_runs WHERE project_id=? AND status IN ('running','paused')", p)
        if n:
            out.append(f"{n} active workflow run(s): cancel or finish them first")
        n = _count(c, """SELECT COUNT(*) FROM executions e LEFT JOIN tasks t ON t.id=e.task_id
                         WHERE (e.project_id=? OR t.project_id=?) AND e.status IN ('scheduled','awaiting_human')""", (project_id, project_id))
        if n:
            out.append(f"{n} execution(s) still running or awaiting a human: resolve them first")
        n = _count(c, "SELECT COUNT(*) FROM unity_runs WHERE project_id=? AND status='running'", p)
        if n:
            out.append(f"{n} Unity run(s) still running")
        n = _count(c, "SELECT COUNT(*) FROM tasks WHERE project_id=? AND deleted_at IS NULL AND status='in_progress'", p)
        if n:
            out.append(f"{n} task(s) in progress: finish or cancel them first")
        n = _count(c, """SELECT COUNT(*) FROM task_dependencies d JOIN tasks a ON a.id=d.task_id JOIN tasks b ON b.id=d.depends_on_id
                         WHERE b.project_id=? AND a.project_id<>? AND a.deleted_at IS NULL""", (project_id, project_id))
        if n:
            out.append(f"{n} task(s) of other projects depend on this project's tasks")
        return out

    def task_blockers(self, task_id: int) -> list[str]:
        c, p = self.conn, (task_id,)
        t = c.execute("SELECT status FROM tasks WHERE id=? AND deleted_at IS NULL", p).fetchone()
        out = []
        if t and t["status"] == "in_progress":
            out.append("the task is in progress: finish or cancel it first")
        n = _count(c, """SELECT COUNT(*) FROM workflow_run_stages s JOIN workflow_runs r ON r.id=s.run_id
                         WHERE s.task_id=? AND r.status IN ('initialized','running','paused')""", p)
        if n:
            out.append(f"the task is a stage of {n} active workflow run(s): cancel the run first")
        n = _count(c, """SELECT COUNT(*) FROM task_dependencies d JOIN tasks t ON t.id=d.task_id
                         WHERE d.depends_on_id=? AND t.deleted_at IS NULL""", p)
        if n:
            out.append(f"{n} task(s) depend on it: remove those dependencies first")
        n = _count(c, "SELECT COUNT(*) FROM executions WHERE task_id=? AND status IN ('scheduled','awaiting_human')", p)
        if n:
            out.append(f"{n} execution(s) still running or awaiting a human")
        n = _count(c, "SELECT COUNT(*) FROM unity_runs WHERE task_id=? AND status='running'", p)
        if n:
            out.append(f"{n} Unity run(s) still running")
        return out

    # ------------------------------------------------------------------ purge machinery
    def _try(self, steps: list[tuple[str, tuple]]) -> bool:
        """Run the statements as one unit; False (and nothing changed) when a foreign key or an append-only trigger refuses."""
        try:
            with transaction(self.conn):
                for sql, args in steps:
                    self.conn.execute(sql, args)
            return True
        except sqlite3.IntegrityError:
            return False

    def _purge_task(self, task_id: int, who_id: str) -> str:
        """Remove the task's own records, then the task; if history still references it, tombstone it. Returns the outcome."""
        c = self.conn
        for table, _ in TASK_OWNED:
            if table == "task_dependencies":
                c.execute("DELETE FROM task_dependencies WHERE task_id=? OR depends_on_id=?", (task_id, task_id))
            else:
                c.execute(f"DELETE FROM {table} WHERE task_id=?", (task_id,))
        if self._try([("DELETE FROM tasks WHERE id=?", (task_id,))]):
            return "removed"
        c.execute("""UPDATE tasks SET deleted_at=strftime('%Y-%m-%dT%H:%M:%S','now'), deleted_by=?, title=?, description='', result='',
                     acceptance_criteria='[]', deliverables='[]' WHERE id=?""", (who_id, f"[deleted task #{task_id}]", task_id))
        return "retained_as_tombstone"

    def _purge_project(self, project_id: int, who_id: str) -> dict[str, Any]:
        c = self.conn
        counts: dict[str, int] = {}
        runs = [r[0] for r in c.execute("SELECT id FROM workflow_runs WHERE project_id=?", (project_id,))]
        runs_removed = 0
        for rid in runs:                                       # a run goes only if no outcome/plan history references it
            if self._try([("DELETE FROM workflow_events WHERE run_id=?", (rid,)),
                          ("DELETE FROM workflow_run_stages WHERE run_id=?", (rid,)),
                          ("DELETE FROM workflow_runs WHERE id=?", (rid,))]):
                runs_removed += 1
        counts["workflow runs"] = runs_removed
        for table, label in PROJECT_OWNED:
            counts[label] = c.execute(f"DELETE FROM {table} WHERE project_id=?", (project_id,)).rowcount
        task_ids = [r[0] for r in c.execute("SELECT id FROM tasks WHERE project_id=? AND deleted_at IS NULL", (project_id,))]
        outcomes = [self._purge_task(t, who_id) for t in task_ids]
        counts["tasks"] = outcomes.count("removed")
        tomb = outcomes.count("retained_as_tombstone")
        if self._try([("DELETE FROM projects WHERE id=?", (project_id,))]):
            project_outcome = "removed"
        else:
            c.execute("""UPDATE projects SET deleted_at=strftime('%Y-%m-%dT%H:%M:%S','now'), deleted_by=?, name=?, description='',
                         genre='', unity_path=NULL, access_mode='members', status='archived' WHERE id=?""",
                      (who_id, f"[deleted project #{project_id}]", project_id))
            project_outcome = "retained_as_tombstone"
        retained = {}
        if project_outcome != "removed":
            for table, label in PROJECT_HISTORY:
                n = _count(c, f"SELECT COUNT(*) FROM {table} WHERE project_id=?", (project_id,))
                if n:
                    retained[label] = n
            if tomb:
                retained["tasks (tombstoned)"] = tomb
        return {"outcome": project_outcome, "removed": {k: v for k, v in counts.items() if v}, "retained": retained}

    def _preview(self, fn) -> Any:
        """Run `fn` inside a transaction and always roll it back: the exact effect, with nothing changed."""
        box: dict = {}
        try:
            with transaction(self.conn):
                box["r"] = fn()
                raise _Rollback()
        except _Rollback:
            pass
        return box["r"]

    # ------------------------------------------------------------------ projects
    def project_inventory(self, project_id: int, principal) -> dict[str, Any]:
        """What deleting the project would do, computed by running the real purge and undoing it. Needs the same authority."""
        who, row = self._authorize_project(principal, project_id)
        shared = [dict(r) for r in self.conn.execute(
            """SELECT a.location AS path, GROUP_CONCAT(DISTINCT b.project_id) AS other_projects FROM project_assets a
               JOIN project_assets b ON b.location=a.location AND b.project_id<>a.project_id
               WHERE a.project_id=? AND a.location<>'' GROUP BY a.location""", (project_id,))]
        effect = self._preview(lambda: self._purge_project(project_id, who.id))
        return {"project": {"id": project_id, "name": row["name"], "status": row["status"], "access_mode": row["access_mode"]},
                "will_remove": effect["removed"], "will_retain": effect["retained"], "outcome": effect["outcome"],
                "blockers": self.project_blockers(project_id), "shared_paths": shared,
                "files": "No file on disk is touched. Shared registrations belong to other projects and are not changed."}

    def delete_project(self, project_id: int, principal, *, confirm_name: str, reason: str) -> dict[str, Any]:
        who, row = self._authorize_project(principal, project_id)
        reason = self._reason(reason)
        name = row["name"]
        if not isinstance(confirm_name, str) or confirm_name != name:
            self._refuse(who, "project.delete_refused", "project", project_id, project_id,
                         "the confirmation text must be the exact project name", ValidationFailed)
        try:
            with transaction(self.conn):
                blockers = self.project_blockers(project_id)       # re-checked inside the write lock: no race
                if blockers:
                    raise ConflictError("cannot delete: " + "; ".join(blockers))
                effect = self._purge_project(project_id, who.id)
                self._log(who, "project.deleted", "project", project_id, project_id, name=name, reason=reason,
                          outcome=effect["outcome"], removed=effect["removed"], retained=effect["retained"])
        except ConflictError as e:
            self._log(who, "project.delete_refused", "project", project_id, project_id, result="denied", reason=str(e)[:300])
            raise
        return {"project_id": project_id, "name": name, **effect}

    # ------------------------------------------------------------------ tasks
    def _task_row(self, task_id: int):
        r = self.conn.execute("SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)).fetchone()
        if r is None:
            from ..core.exceptions import NotFoundError
            raise NotFoundError(f"task {task_id} not found")
        return r

    def _authorize_task(self, task_id: int, principal):
        who = self.identity.require_human(principal, Permission.OPERATE)
        row = self._task_row(task_id)
        from ..tasks.task_manager import _task
        task = _task(row)
        self.policy.authorize("task.remove", who, row["project_id"], task=task, resource=str(task_id))
        return who, row

    def task_inventory(self, task_id: int, principal) -> dict[str, Any]:
        who, row = self._authorize_task(task_id, principal)
        c = self.conn
        have = {label: _count(c, f"SELECT COUNT(*) FROM {t} WHERE task_id=?", (task_id,)) for t, label in TASK_OWNED
                if t != "task_dependencies"}
        have["dependencies"] = _count(c, "SELECT COUNT(*) FROM task_dependencies WHERE task_id=? OR depends_on_id=?", (task_id, task_id))
        history = {"comments": _count(c, "SELECT COUNT(*) FROM task_comments WHERE task_id=?", (task_id,)),
                   "workflow stages": _count(c, "SELECT COUNT(*) FROM workflow_run_stages WHERE task_id=?", (task_id,)),
                   "deliverables": _count(c, "SELECT COUNT(*) FROM deliverables WHERE task_id=?", (task_id,)),
                   "approvals": _count(c, "SELECT COUNT(*) FROM approvals WHERE task_id=?", (task_id,)),
                   "budget entries": _count(c, "SELECT COUNT(*) FROM budget_entries WHERE task_id=?", (task_id,)),
                   "scheduler decisions": _count(c, "SELECT COUNT(*) FROM scheduler_decisions WHERE task_id=?", (task_id,))}
        outcome = self._preview(lambda: self._purge_task(task_id, who.id))
        return {"task": {"id": task_id, "title": row["title"], "status": row["status"], "project_id": row["project_id"]},
                "will_remove": {k: v for k, v in have.items() if v}, "history_that_stays": {k: v for k, v in history.items() if v},
                "outcome": outcome, "blockers": self.task_blockers(task_id),
                "can_archive_instead": row["status"] in ("completed", "cancelled", "failed") and row["archived_at"] is None}

    def delete_task(self, task_id: int, principal, *, confirm: bool, reason: str) -> dict[str, Any]:
        who, row = self._authorize_task(task_id, principal)
        reason = self._reason(reason)
        project_id, title = row["project_id"], row["title"]
        if confirm is not True:
            self._refuse(who, "task.delete_refused", "task", task_id, project_id, "deleting needs explicit confirmation", ValidationFailed)
        try:
            with transaction(self.conn):
                blockers = self.task_blockers(task_id)
                if blockers:
                    raise ConflictError("cannot delete: " + "; ".join(blockers))
                outcome = self._purge_task(task_id, who.id)
                self._log(who, "task.deleted", "task", task_id, project_id, title=title, reason=reason, outcome=outcome,
                          status=row["status"])
        except ConflictError as e:
            self._log(who, "task.delete_refused", "task", task_id, project_id, result="denied", reason=str(e)[:300])
            raise
        return {"task_id": task_id, "outcome": outcome}

    # ------------------------------------------------------------------ release plans and milestones
    def delete_release_plan(self, plan_id: int, principal, *, confirm: bool, reason: str) -> dict[str, Any]:
        """Only a plan nobody has acted on: draft or rejected, with no release approval. A candidate or cleared plan is
        governance evidence and is never deleted (reject it instead). Nothing was ever published by a plan."""
        who = self.identity.require_human(principal, Permission.OPERATE)
        r = self.conn.execute("SELECT * FROM release_plans WHERE id=?", (plan_id,)).fetchone()
        if r is None:
            from ..core.exceptions import NotFoundError
            raise NotFoundError(f"release plan {plan_id} not found")
        project_id = r["project_id"]
        self._project_row(project_id)
        self.policy.authorize("release.remove_plan", who, project_id, resource=str(plan_id))
        reason = self._reason(reason)
        if confirm is not True:
            self._refuse(who, "release_plan.delete_refused", "release_plan", plan_id, project_id, "deleting needs explicit confirmation",
                         ValidationFailed)
        if r["status"] not in ("draft", "rejected") or r["approval_id"] is not None:
            self._refuse(who, "release_plan.delete_refused", "release_plan", plan_id, project_id,
                         "only a draft or rejected plan without a release approval can be deleted")
        with transaction(self.conn):
            self.conn.execute("DELETE FROM release_plans WHERE id=? AND project_id=?", (plan_id, project_id))
            self._log(who, "release_plan.deleted", "release_plan", plan_id, project_id, version=r["version"], status=r["status"],
                      reason=reason)
        return {"plan_id": plan_id}

    def delete_milestone(self, milestone_id: int, principal, *, confirm: bool, reason: str) -> dict[str, Any]:
        who = self.identity.require_human(principal, Permission.OPERATE)
        r = self.conn.execute("SELECT * FROM project_milestones WHERE id=?", (milestone_id,)).fetchone()
        if r is None:
            from ..core.exceptions import NotFoundError
            raise NotFoundError(f"milestone {milestone_id} not found")
        project_id = r["project_id"]
        self._project_row(project_id)
        self.policy.authorize("milestone.remove", who, project_id, resource=str(milestone_id))
        reason = self._reason(reason)
        if confirm is not True:
            self._refuse(who, "milestone.delete_refused", "milestone", milestone_id, project_id,
                         "deleting needs explicit confirmation", ValidationFailed)
        with transaction(self.conn):
            self.conn.execute("DELETE FROM project_milestones WHERE id=? AND project_id=?", (milestone_id, project_id))
            self._log(who, "milestone.deleted", "milestone", milestone_id, project_id, name=r["name"], reason=reason)
        return {"milestone_id": milestone_id}

    # ------------------------------------------------------------------ workspace reset
    def _preserved(self) -> dict[str, int]:
        c = self.conn
        return {"operators": _count(c, "SELECT COUNT(*) FROM operators"), "sessions": _count(c, "SELECT COUNT(*) FROM operator_sessions"),
                "agents": _count(c, "SELECT COUNT(*) FROM agents"), "workflow definitions": _count(c, "SELECT COUNT(*) FROM workflow_definitions"),
                "schema migrations": _count(c, "SELECT COUNT(*) FROM schema_migrations"),
                "studio memory (no project)": _count(c, "SELECT COUNT(*) FROM memory_entries WHERE project_id IS NULL")}

    def _reset_who(self, principal):
        return self.policy.authorize_studio("workspace.reset", principal)

    def reset_inventory(self, principal) -> dict[str, Any]:
        """Complete, exact inventory of what a reset would do (every project previewed by running and undoing the purge)."""
        who = self._reset_who(principal)
        ids = [r[0] for r in self.conn.execute("SELECT id FROM projects WHERE deleted_at IS NULL ORDER BY id")]
        projects, blockers = [], []
        for pid in ids:
            row = self.conn.execute("SELECT name, status, access_mode FROM projects WHERE id=?", (pid,)).fetchone()
            effect = self._preview(lambda pid=pid: self._purge_project(pid, who.id))
            b = self.project_blockers(pid)
            blockers += [f"project #{pid}: {x}" for x in b]
            projects.append({"id": pid, "name": row["name"], "status": row["status"], "access": row["access_mode"],
                             "tasks": _count(self.conn, "SELECT COUNT(*) FROM tasks WHERE project_id=? AND deleted_at IS NULL", (pid,)),
                             "outcome": effect["outcome"], "will_remove": effect["removed"], "will_retain": effect["retained"]})
        return {"projects": projects, "project_count": len(ids), "blockers": blockers, "preserved": self._preserved(),
                "confirm_phrase": CONFIRM_RESET,
                "note": "Append-only history (budget ledger, approvals, memory versions, comments, scheduler decisions, audit log) cannot be "
                        "deleted by design: it stays in the database, hidden from every view. Users, sessions, agents, workflow "
                        "definitions, settings, the schema and the audit log are preserved. No file on disk is touched."}

    def reset_workspace(self, principal, *, confirm_phrase: str, expected_projects: int, reason: str,
                        _after_backup=None) -> dict[str, Any]:
        """Owner-only. Order: authorize, validate the confirmation, check blockers, back up and VERIFY the database, then one
        transaction that purges every project and verifies the final state before it commits. Any failure rolls back."""
        who = self._reset_who(principal)
        reason = self._reason(reason)
        if confirm_phrase != CONFIRM_RESET:
            self._refuse(who, "workspace.reset_refused", "workspace", "", None, f"type exactly {CONFIRM_RESET} to confirm", ValidationFailed)
        inv = self.reset_inventory(principal)
        if expected_projects != inv["project_count"]:
            self._refuse(who, "workspace.reset_refused", "workspace", "", None,
                         f"the workspace changed since the inventory was shown ({inv['project_count']} projects now): review it again",
                         expected=expected_projects, actual=inv["project_count"])
        if inv["blockers"]:
            self._refuse(who, "workspace.reset_refused", "workspace", "", None, "cannot reset: " + "; ".join(inv["blockers"]))
        if self.backups is None:
            self._refuse(who, "workspace.reset_refused", "workspace", "", None, "no backup service: refusing to reset without a verified backup")
        try:
            made = self.backups.create(who, kind="manual", note="automatic backup before workspace reset")
            self.backups.verify(made["backup_id"], who)
        except Exception as e:                                         # no verified backup -> nothing is touched
            self._refuse(who, "workspace.reset_refused", "workspace", "", None,
                         f"the pre-reset backup could not be created and verified ({type(e).__name__}); nothing was changed")
        backup_id = made["backup_id"]
        before = self._preserved()
        if _after_backup is not None:
            _after_backup()                                              # test hook: inject a failure after the backup exists
        removed_total: dict[str, int] = {}
        outcomes = []
        with transaction(self.conn):
            for pr in inv["projects"]:
                effect = self._purge_project(pr["id"], who.id)
                outcomes.append((pr["id"], pr["name"], effect["outcome"]))
                for k, v in effect["removed"].items():
                    removed_total[k] = removed_total.get(k, 0) + v
                self._log(who, "project.deleted", "project", pr["id"], pr["id"], name=pr["name"], reason=reason, via="workspace_reset",
                          outcome=effect["outcome"], removed=effect["removed"], retained=effect["retained"])
            self._verify_final_state(before)
            self._log(who, "workspace.reset", "workspace", "", None, reason=reason, backup_id=backup_id, projects=len(outcomes),
                      removed=removed_total, preserved=before)
        chain = self.audit.verify_chain() if self.audit else {"ok": True}
        return {"backup_id": backup_id, "projects": len(outcomes), "removed": removed_total, "preserved": before,
                "audit_chain_ok": bool(chain.get("ok", chain.get("valid", True))), "outcomes": outcomes}

    def _verify_final_state(self, before: dict[str, int]) -> None:
        """Runs inside the reset transaction: a mismatch raises and rolls the whole reset back."""
        c = self.conn
        if _count(c, "SELECT COUNT(*) FROM projects WHERE deleted_at IS NULL"):
            raise ConflictError("verification failed: visible projects remain; the reset was rolled back")
        if _count(c, "SELECT COUNT(*) FROM tasks WHERE deleted_at IS NULL"):
            raise ConflictError("verification failed: visible tasks remain; the reset was rolled back")
        after = self._preserved()
        if after != before:
            raise ConflictError(f"verification failed: preserved data changed {before} -> {after}; the reset was rolled back")
        if c.execute("PRAGMA foreign_key_check").fetchall():
            raise ConflictError("verification failed: foreign key violations; the reset was rolled back")
