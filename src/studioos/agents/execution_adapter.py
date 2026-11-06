"""Execution adapter: records scheduling, execution, AI attestation and human verification.

Lifecycle (each step is a separate, honest fact):
  schedule()           -> a task is scheduled with a provider           (status: scheduled)
  run()                -> the provider ran (or prepared a human brief)  (executed / awaiting_human / failed)
  attest_ai_result()   -> a HUMAN confirms Claude produced this output  (ai_executed = true)
  verify()             -> a HUMAN confirms the result meets criteria    (verified = true)
"""
from __future__ import annotations

import json
import sqlite3
from typing import Callable, Optional

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import (ApprovalRequired, ConfigurationError, NotFoundError, ProviderError,
                               ValidationFailed, WorkflowError)
from ..core.identity import Actor, Permission, Principal, actor_name
from ..core.models import ExecutionRecord, ExecutionStatus, TaskStatus
from .base_agent import BaseAgent
from ..providers import ProviderRegistry, ProviderRequest

SCHEDULABLE = {TaskStatus.ASSIGNED, TaskStatus.IN_PROGRESS, TaskStatus.REVISION_REQUIRED}


def _rec(r: sqlite3.Row) -> ExecutionRecord:
    d = dict(r)
    d["usage"] = json.loads(d["usage"])
    for k in ("ai_executed", "verified"):
        d[k] = bool(d[k])
    return ExecutionRecord(**d)


class ExecutionAdapter:
    def __init__(self, conn: sqlite3.Connection, tasks, agents, providers: ProviderRegistry, audit=None,
                 default_timeout: float = 30.0, default_model: str = "",
                 mode_lookup: Optional[Callable[[int], Optional[str]]] = None,
                 identity=None, approvals=None):
        self.identity, self.approvals = identity, approvals
        self.conn, self.tasks, self.agents, self.providers = conn, tasks, agents, providers
        self.audit, self.default_timeout, self.default_model = audit, default_timeout, default_model
        self.mode_lookup = mode_lookup

    def _human(self, principal: object, permission: Permission) -> Principal:
        if self.identity is None:
            raise ConfigurationError("ExecutionAdapter has no IdentityService; human attestation is disabled")
        return self.identity.require_human(principal, permission)

    def _audit(self, actor, action, exec_id, **details):
        if self.audit:
            self.audit.log(actor, action, "execution", str(exec_id), category="execution", details=details)

    def get(self, execution_id: int) -> ExecutionRecord:
        r = self.conn.execute("SELECT * FROM executions WHERE id=?", (execution_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"execution {execution_id} not found")
        return _rec(r)

    def list_for_task(self, task_id: int) -> list[ExecutionRecord]:
        return [_rec(r) for r in self.conn.execute(
            "SELECT * FROM executions WHERE task_id=? ORDER BY id", (task_id,))]

    # ------------------------------------------------------------------ steps
    def schedule(self, task_id: int, provider: str, actor: Actor, model: Optional[str] = None) -> ExecutionRecord:
        task = self.tasks.get_task(task_id)
        self.providers.get(provider)                       # unknown provider -> ProviderError
        if not task.assignee_agent_id:
            raise ValidationFailed(f"task {task_id} has no assigned agent")
        if task.status not in SCHEDULABLE:
            raise ValidationFailed(f"task {task_id} is {task.status.value}; cannot schedule execution")
        agent = self.agents.get(task.assignee_agent_id)
        prompt = BaseAgent(agent).build_prompt(task)
        with transaction(self.conn):
            cur = self.conn.execute(
                """INSERT INTO executions (task_id,agent_id,provider,model,prompt,scheduled_by,created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (task_id, agent.id, provider, model or self.default_model, prompt, actor_name(actor), utcnow_iso()))
            self._audit(actor, "execution.scheduled", cur.lastrowid, task_id=task_id, provider=provider)
        return self.get(cur.lastrowid)

    def run(self, execution_id: int, actor: Actor) -> ExecutionRecord:
        rec = self.get(execution_id)
        if rec.status != ExecutionStatus.SCHEDULED:
            raise ValidationFailed(f"execution {execution_id} is {rec.status.value}, not scheduled")
        if self.mode_lookup and self.mode_lookup(rec.task_id) == "planning_only":
            raise WorkflowError("task belongs to a planning-only workflow run; execution is not allowed")
        task = self.tasks.get_task(rec.task_id)
        self._enforce_gate(task)
        req = ProviderRequest(task_id=task.id, agent_id=rec.agent_id, prompt=rec.prompt, model=rec.model,
                              timeout_seconds=self.default_timeout,
                              metadata={"acceptance_criteria": task.acceptance_criteria,
                                        "deliverables": task.deliverables})
        try:
            res = self.providers.get(rec.provider).execute(req)
            status, text, error, ai, usage, model = (res.status, res.text, res.error, res.ai_executed,
                                                      res.usage, res.model)
        except ProviderError as e:
            status, text, error, ai, usage, model = ExecutionStatus.FAILED, "", str(e), False, {}, rec.model
        finished = utcnow_iso() if status != ExecutionStatus.AWAITING_HUMAN else None
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE executions SET status=?, output=?, error=?, ai_executed=?, usage=?, model=?, finished_at=? "
                "WHERE id=?", (status.value, text if status != ExecutionStatus.AWAITING_HUMAN else rec.output,
                               error, int(ai), json.dumps(usage), model, finished, execution_id))
            self._audit(actor, f"execution.{status.value}", execution_id, provider=rec.provider,
                        task_id=rec.task_id, ai_executed=ai)
        return self.get(execution_id)

    def _enforce_gate(self, task) -> None:
        """Execution boundary: a gated task may only execute if it was started under a valid,
        unrevoked approval (checked again here, not just when the task was created)."""
        if task.approval_category is None:
            return
        if task.status != TaskStatus.IN_PROGRESS:
            raise ApprovalRequired(f"task {task.id} requires '{task.approval_category.value}' approval; "
                                   f"it must be started with an approval before it can execute")
        if self.approvals is None or not self.approvals.is_valid_gate(task.gate_approval_id, task.approval_category):
            raise ApprovalRequired(f"the approval gating task {task.id} is missing or has been revoked")

    def attest_ai_result(self, execution_id: int, output: str, principal: Principal,
                         usage: Optional[dict] = None) -> ExecutionRecord:
        """A VERIFIED human states that Claude (run by them in Claude Code) produced `output`."""
        attested_by = self._human(principal, Permission.ATTEST_AI)     # authorize BEFORE revealing anything
        rec = self.get(execution_id)
        if rec.status != ExecutionStatus.AWAITING_HUMAN or rec.provider != "claude_assisted":
            raise ValidationFailed("only claude_assisted executions awaiting a human can be attested")
        if not output.strip() or len(output) > 200_000:
            raise ValidationFailed("output required (max 200k chars)")
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE executions SET status='executed', output=?, ai_executed=1, attested_by=?, usage=?, "
                "finished_at=? WHERE id=?",
                (output, attested_by.id, json.dumps(usage or {"source": "human-attested"}),
                 utcnow_iso(), execution_id))
            self._audit(attested_by, "execution.ai_attested", execution_id, task_id=rec.task_id)
        return self.get(execution_id)

    def verify(self, execution_id: int, principal: Principal, note: str = "") -> ExecutionRecord:
        verified_by = self._human(principal, Permission.VERIFY_RESULTS)
        rec = self.get(execution_id)
        if rec.status != ExecutionStatus.EXECUTED:
            raise ValidationFailed(f"execution {execution_id} is {rec.status.value}; nothing to verify")
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE executions SET verified=1, verified_by=?, verification_note=?, verified_at=? WHERE id=?",
                (verified_by.id, note, utcnow_iso(), execution_id))
            self._audit(verified_by, "execution.verified", execution_id, task_id=rec.task_id)
        return self.get(execution_id)

    # ------------------------------------------------------------- lifecycle
    def lifecycle(self, task_id: int) -> dict[str, bool]:
        task = self.tasks.get_task(task_id)
        recs = self.list_for_task(task_id)
        registered = False
        if task.assignee_agent_id:
            try:
                self.agents.get(task.assignee_agent_id)
                registered = True
            except NotFoundError:
                pass
        return {
            "agent_registered": registered,
            "task_scheduled": bool(recs),
            "task_executed": any(r.status == ExecutionStatus.EXECUTED for r in recs),
            "ai_execution_completed": any(r.status == ExecutionStatus.EXECUTED and r.ai_executed for r in recs),
            "result_verified": any(r.verified for r in recs),
        }
