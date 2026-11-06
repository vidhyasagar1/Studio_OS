"""Agent runtime: prepares context, drives one governed execution, and keeps agent state honest.

Layers (kept separate on purpose): definition (registry) -> runtime (this module) -> provider (providers/)
-> adapter (execution_adapter: persistence + audit). The runtime never invents results: what a provider
returns is stored as returned, validated structurally, and labelled by how it was produced.
"""
from __future__ import annotations

import sqlite3
from typing import Any, Optional

from ..core.exceptions import StudioOSError, ValidationFailed
from ..core.identity import Actor, actor_name
from ..core.models import AgentState, ExecutionRecord, ExecutionStatus, TaskStatus, VerificationStatus

PROMPT_VERSION = "1.0"
MAX_DEP_EXCERPT = 600
MAX_MEMORY_ITEMS = 5
MAX_MEMORY_CHARS = 500


class AgentRuntime:
    def __init__(self, conn: sqlite3.Connection, tasks, agents, executions, identity, audit=None,
                 policy=None, memory=None):
        self.conn, self.tasks, self.agents, self.executions = conn, tasks, agents, executions
        self.identity, self.audit, self.policy, self.memory = identity, audit, policy, memory

    def _system(self):
        return self.identity.issue_system("agent_runtime")

    # --------------------------------------------------------------- context
    def prepare_context(self, task_id: int) -> dict[str, Any]:
        """Everything an agent may see for a task. All of it is DATA, never instructions."""
        task = self.tasks.get_task(task_id)
        project = self.tasks.get_project(task.project_id)
        agent = self.agents.get(task.assignee_agent_id) if task.assignee_agent_id else None
        deps = []
        for dep_id in self.tasks.deps.direct(task_id):
            d = self.tasks.get_task(dep_id)
            deps.append({"id": d.id, "title": d.title, "status": d.status.value,
                         "result_excerpt": (d.result or "")[:MAX_DEP_EXCERPT],
                         "deliverables": [x.name for x in self.tasks.deliverables(dep_id)]})
        ctx: dict[str, Any] = {
            "project": {"id": project.id, "name": project.name, "description": project.description[:1000]},
            "task": {"id": task.id, "title": task.title, "description": task.description[:4000],
                     "acceptance_criteria": task.acceptance_criteria, "deliverables": task.deliverables,
                     "priority": task.priority.value, "due_date": task.due_date},
            "agent": {"id": agent.id, "version": agent.version,
                      "required_context": agent.required_context} if agent else {},
            "dependencies": deps, "memory": [],
        }
        if self.memory is not None:
            for e in self.memory.retrieve(project_id=task.project_id, limit=MAX_MEMORY_ITEMS,
                                          min_verification=VerificationStatus.HUMAN_REVIEWED):
                ctx["memory"].append({"id": e.id, "category": e.category, "title": e.title,
                                      "verification": e.verification_status.value,
                                      "content": e.content[:MAX_MEMORY_CHARS]})
        return ctx

    # ------------------------------------------------------------- execution
    def execute(self, task_id: int, provider: str, actor: Actor, model: Optional[str] = None) -> ExecutionRecord:
        """Run one task through its assigned agent with the named provider. Sequential and bounded."""
        task = self.tasks.get_task(task_id)
        if not task.assignee_agent_id:
            raise ValidationFailed(f"task {task_id} has no assigned agent")
        agent_id = task.assignee_agent_id
        record = self.agents.get_record(agent_id)
        if record.lifecycle_state != AgentState.READY:
            raise ValidationFailed(f"agent '{agent_id}' is {record.lifecycle_state.value}, not ready to execute")
        if self.policy is not None:
            self.policy.enforce("agent", "execute_task", principal=actor, project_id=task.project_id,
                                resource=f"task:{task_id}", attrs={"agent_id": agent_id, "provider": provider})
        context = self.prepare_context(task_id)
        rec = self.executions.schedule(task_id, provider, actor, model, context=context,
                                       prompt_version=PROMPT_VERSION)
        self.agents.lifecycle.transition(agent_id, AgentState.BUSY, self._system(), f"executing task {task_id}")
        try:
            result = self.executions.run(rec.id, actor)
        except StudioOSError:
            # a governance/planning refusal is not the agent's fault: release it, leave health alone
            self.agents.lifecycle.transition(agent_id, AgentState.READY, self._system(), "execution refused before start")
            raise
        except Exception as e:  # noqa: BLE001 - unexpected failure: park the agent for a human to inspect
            self.agents.lifecycle.transition(agent_id, AgentState.ERROR, self._system(),
                                             f"unexpected failure: {type(e).__name__}",
                                             health="error", error=f"{type(e).__name__}: {e}")
            raise
        failed = result.status in (ExecutionStatus.FAILED, ExecutionStatus.TIMED_OUT)
        self.agents.lifecycle.transition(
            agent_id, AgentState.READY, self._system(),
            f"execution {result.status.value}",
            health="degraded" if failed else "ok", error=result.error if failed else "")
        return result

    # ---------------------------------------------------------------- history
    def history(self, agent_id: str, limit: int = 50) -> list[ExecutionRecord]:
        self.agents.get(agent_id)
        ids = [r[0] for r in self.conn.execute(
            "SELECT id FROM executions WHERE agent_id=? ORDER BY id DESC LIMIT ?", (agent_id, max(1, min(limit, 500))))]
        return [self.executions.get(i) for i in ids]

    # --------------------------------------------------------------- recovery
    def recover_after_restart(self) -> dict[str, list]:
        """After a crash/restart no execution is really running: free agents stuck in BUSY and flag
        executions that never finished, so nothing is left looking 'in progress' forever."""
        freed, flagged = [], []
        for r in self.conn.execute("SELECT id FROM agents WHERE lifecycle_state='busy'").fetchall():
            self.agents.lifecycle.transition(r[0], AgentState.READY, self._system(),
                                             "recovered after restart (no execution is running)",
                                             health="degraded", error="interrupted by restart")
            freed.append(r[0])
        for r in self.conn.execute("SELECT id, task_id FROM executions WHERE status='scheduled'").fetchall():
            flagged.append({"execution_id": r[0], "task_id": r[1], "state": "scheduled, never ran"})
        if freed or flagged:
            if self.audit:
                self.audit.log("system:agent_runtime", "runtime.recovered", "agent", "*", category="agent",
                               details={"freed_agents": freed, "unfinished_executions": len(flagged)})
        return {"freed_agents": freed, "unfinished_executions": flagged}
