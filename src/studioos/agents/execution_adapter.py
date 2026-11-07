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
                               ValidationFailed, WorkflowError, PermissionDenied)
from ..core.identity import Actor, Permission, Principal, actor_name
from ..core.models import ExecutionRecord, ExecutionStatus, ProviderStatus, TaskStatus
from .base_agent import BaseAgent
from .validation import validate_output
from ..providers import ProviderRegistry, ProviderRequest

SCHEDULABLE = {TaskStatus.ASSIGNED, TaskStatus.IN_PROGRESS, TaskStatus.REVISION_REQUIRED}


def _rec(r: sqlite3.Row) -> ExecutionRecord:
    d = dict(r)
    for k in ("usage", "context", "validation"):
        d[k] = json.loads(d.get(k) or "{}")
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
        self.policy = None            # injected by the orchestrator

    def _human(self, principal: object, permission: Permission) -> Principal:
        if self.identity is None:
            raise ConfigurationError("ExecutionAdapter has no IdentityService; human attestation is disabled")
        return self.identity.require_human(principal, permission)

    def _project_decision(self, key: str, principal, rec) -> None:
        """Central, project-aware decision for attestation/verification (members-only projects need project review rights)."""
        if self.policy is not None:
            self.policy.authorize(key, principal, self.tasks.get_task(rec.task_id).project_id, resource=f"execution:{rec.id}")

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
    def schedule(self, task_id: int, provider: str, actor: Actor, model: Optional[str] = None,
                 context: Optional[dict] = None, prompt_version: str = "") -> ExecutionRecord:
        task = self.tasks.get_task(task_id)
        self.providers.get(provider)                       # unknown provider -> ProviderError
        if not task.assignee_agent_id:
            raise ValidationFailed(f"task {task_id} has no assigned agent")
        if task.status not in SCHEDULABLE:
            raise ValidationFailed(f"task {task_id} is {task.status.value}; cannot schedule execution")
        agent = self.agents.get(task.assignee_agent_id)
        prompt = BaseAgent(agent).build_prompt(task, context)
        with transaction(self.conn):
            cur = self.conn.execute(
                """INSERT INTO executions (task_id,project_id,agent_id,provider,model,prompt,prompt_version,context,
                   scheduled_by,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (task_id, task.project_id, agent.id, provider, model or self.default_model, prompt, prompt_version,
                 json.dumps(context or {}, default=str), actor_name(actor), utcnow_iso()))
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
        provider = self.providers.get(rec.provider)
        try:
            pstatus = provider.status()
            if self.policy is not None:                  # central decision (default deny, audited)
                try:
                    self.policy.enforce("provider", "use", principal=actor, project_id=task.project_id,
                                        resource=rec.provider,
                                        attrs={"status": pstatus, "external": bool(getattr(provider, "external", False))})
                except (PermissionDenied, ApprovalRequired) as e:
                    raise ProviderError(f"provider {rec.provider} refused by policy: {e} ({provider.status_reason()})") from None
            elif pstatus != ProviderStatus.AVAILABLE:    # never call a provider that reports itself unavailable
                raise ProviderError(f"provider {rec.provider} is {pstatus.value}: {provider.status_reason()}")
            res = provider.execute(req)
            status, text, error, ai, usage, model = (res.status, res.text, res.error, res.ai_executed,
                                                      res.usage, res.model)
        except ProviderError as e:
            status, text, error, ai, usage, model = ExecutionStatus.FAILED, "", str(e), False, {}, rec.model
        finished = utcnow_iso() if status != ExecutionStatus.AWAITING_HUMAN else None
        validation = validate_output(text) if status == ExecutionStatus.EXECUTED else {}
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE executions SET status=?, output=?, error=?, ai_executed=?, usage=?, model=?, finished_at=?, "
                "validation=?, output_ref=? WHERE id=?",
                (status.value, text if status != ExecutionStatus.AWAITING_HUMAN else rec.output,
                 error, int(ai), json.dumps(usage), model, finished, json.dumps(validation),
                 f"execution:{execution_id}" if status == ExecutionStatus.EXECUTED else "", execution_id))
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
        self._project_decision("execution.attest", principal, rec)
        if rec.status != ExecutionStatus.AWAITING_HUMAN or rec.provider != "claude_assisted":
            raise ValidationFailed("only claude_assisted executions awaiting a human can be attested")
        if not output.strip() or len(output) > 200_000:
            raise ValidationFailed("output required (max 200k chars)")
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE executions SET status='executed', output=?, ai_executed=1, attested_by=?, usage=?, "
                "finished_at=?, validation=?, output_ref=? WHERE id=?",
                (output, attested_by.id, json.dumps(usage or {"source": "human-attested"}),
                 utcnow_iso(), json.dumps(validate_output(output)), f"execution:{execution_id}", execution_id))
            self._audit(attested_by, "execution.ai_attested", execution_id, task_id=rec.task_id)
        return self.get(execution_id)

    def verify(self, execution_id: int, principal: Principal, note: str = "") -> ExecutionRecord:
        verified_by = self._human(principal, Permission.VERIFY_RESULTS)
        rec = self.get(execution_id)
        self._project_decision("execution.verify", principal, rec)
        if rec.status != ExecutionStatus.EXECUTED:
            raise ValidationFailed(f"execution {execution_id} is {rec.status.value}; nothing to verify")
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE executions SET verified=1, verified_by=?, verification_note=?, verified_at=? WHERE id=?",
                (verified_by.id, note, utcnow_iso(), execution_id))
            self._audit(verified_by, "execution.verified", execution_id, task_id=rec.task_id)
        return self.get(execution_id)

    def abandon(self, execution_id: int, principal: Principal, reason: str) -> ExecutionRecord:
        """A verified human closes an execution that will never finish (e.g. it crashed after being scheduled), so the
        task can be scheduled again. Recorded as FAILED with the reason; nothing is deleted."""
        who = self._human(principal, Permission.OPERATE)
        rec = self.get(execution_id)
        if rec.status not in (ExecutionStatus.SCHEDULED, ExecutionStatus.AWAITING_HUMAN):
            raise ValidationFailed(f"execution {execution_id} is {rec.status.value}; only unfinished executions can be abandoned")
        if not reason or not reason.strip():
            raise ValidationFailed("a reason is required to abandon an execution")
        with transaction(self.conn):
            self.conn.execute("UPDATE executions SET status='failed', error=?, finished_at=? WHERE id=?",
                              (f"abandoned by {who.id}: {reason.strip()}"[:500], utcnow_iso(), execution_id))
            self._audit(who, "execution.abandoned", execution_id, task_id=rec.task_id, reason=reason.strip())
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
