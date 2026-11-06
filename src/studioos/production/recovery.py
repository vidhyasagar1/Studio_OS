"""Failure handling for autonomous work: error classification, bounded retries, stalled-task detection, checkpoints
and failure reports. Nothing here re-executes work. A retry only moves a FAILED task back to PENDING (the scheduler,
under the project's execution mode and every gate, decides whether it runs again).

Non-idempotent actions are never retried blindly: the caller must state that it verified the earlier attempt did not
take effect."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import (ApprovalRequired, ConfigurationError, PermissionDenied, ProviderDisabled,
                               ValidationFailed)
from ..core.identity import Permission
from ..core.models import TaskStatus

MAX_RETRIES = 3
CLASSIFICATIONS = ("transient", "permanent", "policy", "unknown")


def classify(error: BaseException | str) -> str:
    """policy: governance refused (retrying cannot help). transient: environmental/timeouts. permanent: bad input."""
    if isinstance(error, (PermissionDenied, ApprovalRequired)):
        return "policy"
    if isinstance(error, (ValidationFailed, ProviderDisabled, ConfigurationError)):
        return "permanent"
    if isinstance(error, (TimeoutError, OSError, sqlite3.OperationalError, ConnectionError)):
        return "transient"
    text = str(error).lower()
    if any(w in text for w in ("timed out", "timeout", "temporarily", "busy", "locked")):
        return "transient"
    if any(w in text for w in ("denied", "not allowed", "approval required", "policy")):
        return "policy"
    if any(w in text for w in ("disabled", "not configured", "unavailable")):
        return "permanent"
    return "unknown"


class RecoveryService:
    policy = None

    def _gate(self, cap: str, principal, project_id: int):
        """Project capability check through the central policy engine (default deny, audited)."""
        if self.policy is None:
            raise PermissionDenied("policy engine is not configured: refusing the action")
        return self.policy.enforce("production", cap, principal=principal, project_id=project_id)
    def __init__(self, conn: sqlite3.Connection, tasks, identity, audit=None, max_retries: int = MAX_RETRIES):
        self.conn, self.tasks, self.identity, self.audit = conn, tasks, identity, audit
        self.max_retries = max_retries

    def _project_of(self, task_id: int) -> int:
        return self.tasks.get_task(task_id).project_id

    def record_failure(self, task_id: int, error: BaseException | str, idempotent: bool = True) -> dict:
        cls = classify(error)
        msg = (str(error) or type(error).__name__)[:1000]
        pid = self._project_of(task_id)
        with transaction(self.conn):
            cur = self.conn.execute(
                "INSERT INTO task_failures (task_id,classification,message,idempotent,at) VALUES (?,?,?,?,?)",
                (task_id, cls, msg, int(idempotent), utcnow_iso()))
            if self.audit:
                self.audit.log("system:recovery", "recovery.failure_recorded", "task", str(task_id), category="recovery",
                               project_id=pid, result="failure", details={"classification": cls, "idempotent": idempotent})
        return {"id": cur.lastrowid, "classification": cls}

    def failures(self, task_id: int) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM task_failures WHERE task_id=? ORDER BY id", (task_id,))]

    def retry_task(self, task_id: int, principal, confirm_not_executed: bool = False) -> dict:
        """FAILED -> PENDING, within limits. Refuses: policy/permanent failures, exhausted retries, and
        non-idempotent failures that were not verified as not-executed."""
        p = self.identity.require_human(principal, Permission.OPERATE)
        task = self.tasks.get_task(task_id)
        self._gate("operate", p, task.project_id)
        if task.status != TaskStatus.FAILED:
            raise ValidationFailed(f"only a failed task can be retried (status is '{task.status.value}')")
        fails = self.failures(task_id)
        retries = self.conn.execute(
            "SELECT COUNT(*) FROM task_history WHERE task_id=? AND from_status='failed' AND to_status='pending'",
            (task_id,)).fetchone()[0]
        if retries >= self.max_retries:
            self._deny(p, task, "retry limit reached")
            raise ValidationFailed(f"retry limit ({self.max_retries}) reached; escalate to a human decision")
        last = fails[-1] if fails else None
        if last and last["classification"] in ("policy", "permanent"):
            self._deny(p, task, f"{last['classification']} failure")
            raise ValidationFailed(f"last failure is '{last['classification']}': retrying cannot succeed; fix the cause first")
        if last and not last["idempotent"] and not confirm_not_executed:
            self._deny(p, task, "non-idempotent failure not verified")
            raise ValidationFailed("the failed action is not idempotent: verify it did not already take effect and "
                                   "pass confirm_not_executed=True")
        self.tasks.transition(task_id, TaskStatus.PENDING, p, f"retry {retries + 1}/{self.max_retries}")
        self.checkpoint(task.project_id, "retry", {"attempt": retries + 1}, task_id)
        return {"task_id": task_id, "attempt": retries + 1, "remaining": self.max_retries - retries - 1}

    def _deny(self, p, task, why: str) -> None:
        if self.audit:
            self.audit.log(p, "recovery.retry_refused", "task", str(task.id), category="recovery",
                           project_id=task.project_id, result="denied", details={"reason": why})

    def cancel_task(self, task_id: int, principal, reason: str):
        p = self.identity.require_human(principal, Permission.OPERATE)
        self._gate("operate", p, self._project_of(task_id))
        if not reason.strip():
            raise ValidationFailed("a reason is required")
        return self.tasks.transition(task_id, TaskStatus.CANCELLED, p, reason)

    def checkpoint(self, project_id: int, label: str, data: Optional[dict] = None, task_id: Optional[int] = None) -> int:
        blob = json.dumps(data or {}, default=str)
        if len(blob) > 100_000:
            raise ValidationFailed("checkpoint data too large")
        with transaction(self.conn):
            cur = self.conn.execute("INSERT INTO checkpoints (project_id,task_id,label,data,at) VALUES (?,?,?,?,?)",
                                    (project_id, task_id, label, blob, utcnow_iso()))
        return cur.lastrowid

    def checkpoints(self, project_id: int, limit: int = 50) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM checkpoints WHERE project_id=? ORDER BY id DESC LIMIT ?", (project_id, limit))]

    def stalled_tasks(self, project_id: int, minutes: int = 60, now: Optional[datetime] = None) -> list[dict]:
        """In-progress tasks with no status change for `minutes` and no running execution."""
        cutoff = ((now or datetime.now(timezone.utc)) - timedelta(minutes=minutes)).isoformat(timespec="seconds")
        out = []
        for t in self.tasks.list_tasks(project_id=project_id, status=TaskStatus.IN_PROGRESS):
            if t.updated_at and t.updated_at < cutoff:
                running = self.conn.execute(
                    "SELECT COUNT(*) FROM executions WHERE task_id=? AND status IN ('scheduled','awaiting_human')",
                    (t.id,)).fetchone()[0]
                out.append({"task_id": t.id, "title": t.title, "last_change": t.updated_at,
                            "open_executions": running})
        return out

    def failure_report(self, project_id: int) -> dict:
        failed = self.tasks.list_tasks(project_id=project_id, status=TaskStatus.FAILED)
        rows = []
        for t in failed:
            fs = self.failures(t.id)
            rows.append({"task_id": t.id, "title": t.title, "failures": len(fs),
                         "last": fs[-1]["classification"] if fs else "unrecorded",
                         "message": fs[-1]["message"] if fs else ""})
        return {"project_id": project_id, "failed_tasks": rows, "stalled": self.stalled_tasks(project_id),
                "retry_limit": self.max_retries}

    # ------------------------------------------------------------------ hardening
    executions = None            # ExecutionAdapter, injected by the orchestrator
    unity_runner = None          # UnityRunner, injected by the orchestrator

    def validate_checkpoint(self, checkpoint_id: int) -> dict:
        """A checkpoint is only trustworthy if it is well-formed and still consistent with the records it names."""
        r = self.conn.execute("SELECT * FROM checkpoints WHERE id=?", (checkpoint_id,)).fetchone()
        if r is None:
            return {"id": checkpoint_id, "valid": False, "problems": ["checkpoint does not exist"]}
        problems: list[str] = []
        try:
            data = json.loads(r["data"])
            if not isinstance(data, dict):
                problems.append("data is not a JSON object")
                data = {}
        except ValueError:
            problems.append("data is not valid JSON")
            data = {}
        if self.conn.execute("SELECT 1 FROM projects WHERE id=?", (r["project_id"],)).fetchone() is None:
            problems.append("project no longer exists")
        if r["task_id"] is not None:
            t = self.conn.execute("SELECT project_id FROM tasks WHERE id=?", (r["task_id"],)).fetchone()
            if t is None:
                problems.append("task no longer exists")
            elif t["project_id"] != r["project_id"]:
                problems.append("task belongs to a different project than the checkpoint")
        if r["at"] > utcnow_iso():
            problems.append("checkpoint is dated in the future")
        for key, table in (("execution_id", "executions"), ("run_id", "unity_runs")):
            if key in data:
                value = data[key]
                row = self.conn.execute(f"SELECT 1 FROM {table} WHERE id=?", (value,)).fetchone() \
                    if isinstance(value, int) else None
                if row is None:
                    problems.append(f"{key} {value!r} does not exist")
        return {"id": checkpoint_id, "valid": not problems, "problems": problems, "label": r["label"]}

    def partial_work(self, project_id: int) -> list[dict]:
        """Work that started but has no recorded outcome: the cases where a human must look before anything repeats."""
        out: list[dict] = []
        for r in self.conn.execute(
                """SELECT e.id, e.task_id, e.status, e.created_at FROM executions e JOIN tasks t ON t.id=e.task_id
                   WHERE t.project_id=? AND e.status IN ('scheduled','awaiting_human')""", (project_id,)):
            out.append({"kind": "unfinished_execution", "execution_id": r["id"], "task_id": r["task_id"],
                        "status": r["status"], "since": r["created_at"]})
        for r in self.conn.execute("SELECT id, kind, started_at FROM unity_runs WHERE project_id=? AND status='running'",
                                   (project_id,)):
            out.append({"kind": "unity_run_without_outcome", "run_id": r["id"], "run_kind": r["kind"],
                        "since": r["started_at"]})
        for t in self.tasks.list_tasks(project_id=project_id, status=TaskStatus.IN_PROGRESS):
            if not self.conn.execute("SELECT 1 FROM executions WHERE task_id=?", (t.id,)).fetchone():
                out.append({"kind": "in_progress_without_execution", "task_id": t.id, "since": t.updated_at})
        return out

    def inspect_failed_task(self, task_id: int) -> dict:
        """Everything a human needs to decide on a retry: failures, executions, checkpoints, limits and advice."""
        task = self.tasks.get_task(task_id)
        fails = self.failures(task_id)
        retries = self.conn.execute(
            "SELECT COUNT(*) FROM task_history WHERE task_id=? AND from_status='failed' AND to_status='pending'",
            (task_id,)).fetchone()[0]
        last = fails[-1] if fails else None
        if task.status != TaskStatus.FAILED:
            advice = f"task is {task.status.value}, not failed"
        elif retries >= self.max_retries:
            advice = "retry limit reached: escalate or cancel"
        elif last and last["classification"] in ("policy", "permanent"):
            advice = f"{last['classification']} failure: fix the cause (retry cannot succeed)"
        elif last and not last["idempotent"]:
            advice = "not idempotent: verify the action did not already take effect, then retry with confirmation"
        else:
            advice = "retry is possible"
        execs = [{"id": e.id, "status": e.status.value, "provider": e.provider, "error": e.error[:300]}
                 for e in (self.executions.list_for_task(task_id) if self.executions else [])]
        cps = [dict(r) for r in self.conn.execute(
            "SELECT id,label,at FROM checkpoints WHERE task_id=? ORDER BY id DESC LIMIT 10", (task_id,))]
        return {"task_id": task_id, "title": task.title, "status": task.status.value, "failures": fails,
                "retries_used": retries, "retries_left": max(0, self.max_retries - retries), "executions": execs,
                "checkpoints": cps, "advice": advice}

    def resume(self, task_id: int, principal, reason: str, confirm_not_executed: bool = False) -> dict:
        """Manual recovery decided by a verified human.
        * FAILED task: bounded retry (same rules as retry_task, including the idempotency confirmation).
        * IN_PROGRESS task with unfinished executions: those executions are closed as abandoned (nothing is
          re-run) so the scheduler may schedule the task again. Needs confirm_not_executed=True.
        Nothing is repeated automatically and nothing is deleted."""
        p = self.identity.require_human(principal, Permission.OPERATE)
        if not reason.strip():
            raise ValidationFailed("a reason is required")
        task = self.tasks.get_task(task_id)
        self._gate("operate", p, task.project_id)
        if task.status == TaskStatus.FAILED:
            return {"action": "retried", **self.retry_task(task_id, p, confirm_not_executed=confirm_not_executed)}
        if task.status == TaskStatus.IN_PROGRESS and self.executions is not None:
            open_execs = [e for e in self.executions.list_for_task(task_id)
                          if e.status.value in ("scheduled", "awaiting_human")]
            if not open_execs:
                raise ValidationFailed("nothing to resume: the task has no unfinished execution")
            if not confirm_not_executed:
                raise ValidationFailed("confirm_not_executed=True is required: abandoning an execution is only safe "
                                       "if its action did not already take effect")
            with transaction(self.conn):                  # all or nothing: a failure leaves every execution untouched
                for e in open_execs:
                    self.executions.abandon(e.id, p, f"resume: {reason.strip()}")
                self.checkpoint(task.project_id, "resume", {"abandoned": [e.id for e in open_execs]}, task_id)
            return {"action": "abandoned_unfinished_executions", "execution_ids": [e.id for e in open_execs]}
        raise ValidationFailed(f"task is {task.status.value}: only failed tasks or in-progress tasks with unfinished "
                               "executions can be resumed")
