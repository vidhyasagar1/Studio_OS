"""Deterministic, SEQUENTIAL scheduler. It decides what is eligible and (on request) runs it, one task at a time.

Safety properties (each covered by tests):
* respects dependencies, project boundaries (one project per call), workflow mode/state, agent state and
  permissions, and approval requirements (a gated task is only started with a valid approval requested for it);
* never executes a task twice (an executed task is only eligible again after a human sends it for revision);
* records every decision (`scheduler_decisions`), including WHY something was not eligible;
* bounded: at most MAX_PER_RUN tasks per call, no threads, no background loops, no timers.
Moving a task to REVIEW after an execution only means "output exists, a human must review it".
"""
from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any, Optional

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import PermissionDenied, StudioOSError, ValidationFailed
from ..core.identity import Permission, PrincipalType
from ..core.models import PRIORITY_RANK, SchedulerDecision, Task, TaskStatus

ACTIONABLE = (TaskStatus.ASSIGNED, TaskStatus.READY, TaskStatus.REVISION_REQUIRED)
EXECUTABLE = (TaskStatus.ASSIGNED, TaskStatus.REVISION_REQUIRED, TaskStatus.IN_PROGRESS)
MAX_PER_RUN = 5


class Scheduler:
    def __init__(self, tasks, *, conn: Optional[sqlite3.Connection] = None, agents=None, approvals=None, policy=None,
                 runtime=None, identity=None, audit=None, workflows=None):
        self.tasks, self.conn = tasks, conn or tasks.conn
        self.agents, self.approvals, self.policy, self.runtime = agents, approvals, policy, runtime
        self.identity, self.audit, self.workflows = identity, audit, workflows

    # ---------------------------------------------------- simple listings (unchanged API)
    def next_actions(self, project_id: Optional[int] = None, limit: int = 20) -> list[Task]:
        """Actionable tasks ordered by priority, then due date (undated last), then id."""
        items: list[Task] = []
        for st in ACTIONABLE:
            items += self.tasks.list_tasks(project_id=project_id, status=st)
        items.sort(key=lambda t: (PRIORITY_RANK[t.priority], t.due_date is None, t.due_date or "", t.id))
        return items[:max(1, limit)]

    def overdue(self, today: Optional[date] = None, project_id: Optional[int] = None) -> list[Task]:
        return self.tasks.list_tasks(project_id=project_id, overdue_before=(today or date.today()).isoformat())

    def waiting_on_review(self, project_id: Optional[int] = None) -> list[Task]:
        return self.tasks.list_tasks(project_id=project_id, status=TaskStatus.REVIEW)

    # --------------------------------------------------------------- decisions
    def _record(self, project_id, task_id, decision: str, reason: str, actor: str) -> None:
        with transaction(self.conn):
            self.conn.execute("INSERT INTO scheduler_decisions (at,project_id,task_id,decision,reason,actor) VALUES (?,?,?,?,?,?)",
                              (utcnow_iso(), project_id, task_id, decision, reason[:500], actor))

    def decisions(self, task_id: Optional[int] = None, project_id: Optional[int] = None, limit: int = 100) -> list[SchedulerDecision]:
        q, a = "SELECT * FROM scheduler_decisions WHERE 1=1", []
        if task_id is not None:
            q, a = q + " AND task_id=?", [*a, task_id]
        if project_id is not None:
            q, a = q + " AND project_id=?", [*a, project_id]
        return [SchedulerDecision(**dict(r)) for r in self.conn.execute(q + " ORDER BY id DESC LIMIT ?", [*a, max(1, min(limit, 1000))])]

    def _linked_approval(self, task: Task) -> Optional[int]:
        """An approved, unused, unrevoked, unexpired approval of the task's category requested FOR this task."""
        if task.approval_category is None:
            return None
        row = self.conn.execute(
            """SELECT id FROM approvals WHERE task_id=? AND category=? AND status='approved' AND consumed=0
               AND revoked_at IS NULL AND expires_at > ? ORDER BY id LIMIT 1""",
            (task.id, task.approval_category.value, utcnow_iso())).fetchone()
        return row[0] if row else None

    def _already_executed(self, task_id: int) -> Optional[str]:
        active = self.conn.execute("SELECT id FROM executions WHERE task_id=? AND status IN ('scheduled','awaiting_human')",
                                   (task_id,)).fetchone()
        if active:
            return f"execution {active[0]} is already pending"
        executed = self.conn.execute("SELECT COUNT(*) FROM executions WHERE task_id=? AND status='executed'", (task_id,)).fetchone()[0]
        revisions = self.conn.execute("SELECT COUNT(*) FROM task_history WHERE task_id=? AND to_status='revision_required'",
                                      (task_id,)).fetchone()[0]
        return "already executed (needs a revision request before it can run again)" if executed > revisions else None

    def evaluate_task(self, task: Task) -> tuple[bool, str, Optional[int]]:
        """(eligible, reason, approval_id_to_use). Never changes anything."""
        if task.status not in EXECUTABLE:
            return False, f"task is {task.status.value}", None
        if (dup := self._already_executed(task.id)):
            return False, dup, None
        if self.tasks.deps.unmet(task.id):
            return False, f"waiting for dependencies {self.tasks.deps.unmet(task.id)}", None
        if self.workflows is not None:
            run = self.workflows.run_for_task(task.id)
            if run is not None and (run.status.value != "running" or run.mode != "manual_execution"):
                return False, f"workflow run {run.id} is {run.status.value} in {run.mode} mode", None
        gate = task.gate_approval_id if (task.status == TaskStatus.IN_PROGRESS and self.approvals
                                         and self.approvals.is_valid_gate(task.gate_approval_id, task.approval_category)) else None
        linked = self._linked_approval(task) if gate is None else None
        decision = self.policy.evaluate("task", "schedule", attrs={"task": task, "valid_gate": bool(gate or linked)}) \
            if self.policy else None
        if decision is not None and not decision.allowed:
            return False, decision.reason, None
        return True, "eligible", linked

    def plan(self, project_id: int, limit: int = 20) -> list[dict[str, Any]]:
        """Evaluate every candidate task of ONE project, record each decision, and return them in run order."""
        self.tasks.get_project(project_id)
        out = []
        cands = [t for st in EXECUTABLE for t in self.tasks.list_tasks(project_id=project_id, status=st)]
        cands.sort(key=lambda t: (PRIORITY_RANK[t.priority], t.due_date is None, t.due_date or "", t.id))
        for t in cands[:max(1, limit)]:
            ok, reason, approval_id = self.evaluate_task(t)
            self._record(project_id, t.id, "eligible" if ok else "ineligible", reason, "system:scheduler")
            out.append({"task_id": t.id, "title": t.title, "eligible": ok, "reason": reason, "approval_id": approval_id})
        return out

    def preview(self, project_id: int, limit: int = 50, principal=None) -> list[dict[str, Any]]:
        """Read-only twin of plan(): the same eligibility evaluation WITHOUT recording scheduler decisions.
        Project membership is always enforced: a verified `principal` is checked, no principal is an anonymous caller (legacy
        open projects only); trusted components pass a system principal."""
        if self.policy is not None:                       # None = anonymous: legacy open projects only
            self.policy.authorize("task.read", principal, project_id, resource="scheduler.preview")
        self.tasks.get_project(project_id)
        cands = [t for st in EXECUTABLE for t in self.tasks.list_tasks(project_id=project_id, status=st)]
        cands.sort(key=lambda t: (PRIORITY_RANK[t.priority], t.due_date is None, t.due_date or "", t.id))
        out = []
        for t in cands[:max(1, limit)]:
            ok, reason, approval_id = self.evaluate_task(t)
            out.append({"task_id": t.id, "title": t.title, "eligible": ok, "reason": reason, "approval_id": approval_id})
        return out

    # --------------------------------------------------------------------- run
    def run(self, project_id: int, principal, provider: str = "deterministic", limit: int = 1) -> dict[str, Any]:
        """Execute up to `limit` eligible tasks of ONE project, strictly one after another."""
        if self.runtime is None or self.identity is None:
            raise ValidationFailed("scheduler is not wired to an agent runtime")
        p = self.identity.verify(principal)
        if p.type is PrincipalType.AGENT:
            raise PermissionDenied("agents cannot trigger the scheduler")
        if p.type is PrincipalType.HUMAN:
            self.identity.require_human(p, Permission.OPERATE)
        limit = max(1, min(int(limit), MAX_PER_RUN))
        if self.policy is not None:
            self.policy.enforce("production", "execute", principal=p, project_id=project_id)
        mode = self.tasks.get_project(project_id).execution_mode
        if mode == "planning_only":
            raise PermissionDenied("project is in planning_only mode: plans and drafts only, no execution")
        if p.type is PrincipalType.SYSTEM and mode != "bounded_local":
            raise PermissionDenied("unattended execution requires the project to be in bounded_local mode")
        system = self.identity.issue_system("scheduler")
        results: list[dict[str, Any]] = []
        for item in self.plan(project_id):
            if len(results) >= limit:
                break
            if not item["eligible"]:
                continue
            task = self.tasks.get_task(item["task_id"])
            try:
                if task.status != TaskStatus.IN_PROGRESS:
                    self.tasks.transition(task.id, TaskStatus.IN_PROGRESS, system, "started by scheduler", item["approval_id"])
                rec = self.runtime.execute(task.id, provider, system)
                valid = bool(rec.validation.get("valid"))
                if rec.status.value == "executed" and valid:
                    self.tasks.transition(task.id, TaskStatus.REVIEW, system, "execution output awaits human review")
                self._record(project_id, task.id, "scheduled", f"execution {rec.id} -> {rec.status.value}", "system:scheduler")
                if rec.status.value in ("failed", "timed_out") and getattr(self, "recovery", None) is not None:
                    self.recovery.record_failure(task.id, rec.error or rec.status.value)
                results.append({"task_id": task.id, "execution_id": rec.id, "status": rec.status.value, "output_valid": valid})
            except StudioOSError as e:
                self._record(project_id, task.id, "failed", str(e), "system:scheduler")
                if getattr(self, "recovery", None) is not None:
                    self.recovery.record_failure(task.id, e)
                results.append({"task_id": task.id, "error": str(e)})
            except Exception as e:  # noqa: BLE001 - an unexpected bug must leave a trace, then surface
                self._record(project_id, task.id, "failed", f"unexpected {type(e).__name__}: {e}", "system:scheduler")
                raise
        if self.audit:
            self.audit.log(principal, "scheduler.run", "project", str(project_id), category="workflow",
                           details={"executed": len([r for r in results if "execution_id" in r]), "limit": limit},
                           project_id=project_id)
        return {"project_id": project_id, "results": results, "considered": len(self.decisions(project_id=project_id, limit=1))}

    def autonomous_tick(self, project_id: int, provider: str = "deterministic") -> dict[str, Any]:
        """Bounded local autonomy: ONE eligible task, only in bounded_local mode, only with a local provider, under
        every normal gate (approvals, budget, policy, output validation). Output still lands in human review."""
        if provider not in ("deterministic", "claude_assisted"):
            raise PermissionDenied("bounded local autonomy only allows local providers")
        if self.tasks.get_project(project_id).execution_mode != "bounded_local":
            raise PermissionDenied("project is not in bounded_local mode")
        system = self.identity.issue_system("autonomy")
        return self.run(project_id, system, provider=provider, limit=1)
