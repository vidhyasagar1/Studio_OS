"""Reports computed from real database state only. Nothing is estimated or invented."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from ..core.database import utcnow_iso
from ..core.exceptions import ValidationFailed
from ..core.models import ApprovalStatus, TaskStatus


class ReportManager:
    def __init__(self, conn, tasks, budget, approvals, agents, audit, workflows, executions, scheduler, memory):
        self.conn, self.tasks, self.budget, self.approvals = conn, tasks, budget, approvals
        self.agents, self.audit, self.workflows = agents, audit, workflows
        self.executions, self.scheduler, self.memory = executions, scheduler, memory
        self.policy = None            # PolicyManager, injected by the orchestrator

    def _visible(self, principal) -> list[int]:
        """Projects the caller may view. None = anonymous (legacy open projects only); trusted components pass a system
        principal. Reports aggregate ONLY over these projects, so a members-only project never leaks through a total."""
        ids = [p.id for p in self.tasks.list_projects()]
        if self.policy is None or self.policy.access is None:
            return ids
        return self.policy.access.visible_project_ids(principal, ids)

    def _authorize_project(self, principal, project_id: int) -> None:
        if self.policy is not None:
            self.policy.authorize("task.read", principal, project_id, resource="report")

    _EXECUTION_KEYS = ("scheduled", "executed", "ai_execution_completed", "verified", "awaiting_human", "failed_or_timed_out")

    @staticmethod
    def _merge(counts: list[dict[str, int]], zero: dict[str, int]) -> dict[str, int]:
        out: dict[str, int] = dict(zero)
        for c in counts:
            for k, v in c.items():
                out[k] = out.get(k, 0) + v
        return out

    def _status_counts(self, project_id: Optional[int] = None) -> dict[str, int]:
        counts = {s.value: 0 for s in TaskStatus}
        for t in self.tasks.list_tasks(project_id=project_id):
            counts[t.status.value] += 1
        return counts

    def _execution_counts(self, project_id: Optional[int] = None) -> dict[str, int]:
        q = "SELECT e.* FROM executions e JOIN tasks t ON t.id=e.task_id"
        args: tuple = ()
        if project_id is not None:
            q, args = q + " WHERE t.project_id=?", (project_id,)
        rows = self.conn.execute(q, args).fetchall()
        return {"scheduled": len(rows),
                "executed": sum(r["status"] == "executed" for r in rows),
                "ai_execution_completed": sum(r["status"] == "executed" and r["ai_executed"] for r in rows),
                "verified": sum(bool(r["verified"]) for r in rows),
                "awaiting_human": sum(r["status"] == "awaiting_human" for r in rows),
                "failed_or_timed_out": sum(r["status"] in ("failed", "timed_out") for r in rows)}

    def studio_report(self, principal=None) -> dict[str, Any]:
        agents = self.agents.list()
        ids = self._visible(principal)
        marks = ",".join("?" * len(ids)) or "NULL"
        return {
            "generated_at": utcnow_iso(),
            "agents": {"registered": len(agents),
                       "active": sum(a.status.value == "active" for a in agents)},
            "projects": len(ids),
            "tasks_by_status": self._merge([self._status_counts(i) for i in ids], {s.value: 0 for s in TaskStatus}),
            "pending_approvals": len([a for a in self.approvals.pending() if a.project_id is None or a.project_id in ids]),
            "workflow_runs": sum(len(self.workflows.list_runs(i)) for i in ids),
            "executions": self._merge([self._execution_counts(i) for i in ids], {k: 0 for k in self._EXECUTION_KEYS}),
            "audit_entries": self.conn.execute(
                f"SELECT COUNT(*) FROM audit_log WHERE project_id IS NULL OR project_id IN ({marks})", ids).fetchone()[0],
        }

    def project_report(self, project_id: int, principal=None) -> dict[str, Any]:
        self._authorize_project(principal, project_id)
        project = self.tasks.get_project(project_id)
        return {
            "generated_at": utcnow_iso(), "project": project.model_dump(),
            "tasks_by_status": self._status_counts(project_id),
            "overdue": [t.id for t in self.scheduler.overdue(project_id=project_id)],
            "next_actions": [t.id for t in self.scheduler.next_actions(project_id, 5)],
            "workflows": [self.workflows.progress(r.id) for r in self.workflows.list_runs(project_id)],
            "budget": self.budget.summary(project_id).model_dump(),
            "executions": self._execution_counts(project_id),
        }

    def quality_report(self, project_id: Optional[int] = None, principal=None) -> dict[str, Any]:
        """Completion quality: how much 'completed' work has evidence, and what is still unverified."""
        if project_id is not None:
            self._authorize_project(principal, project_id)
            ids = [project_id]
        else:
            ids = self._visible(principal)
        tasks = [t for i in ids for t in self.tasks.list_tasks(project_id=i)]
        completed = [t for t in tasks if t.status == TaskStatus.COMPLETED]
        with_exec, verified = [], []
        for t in completed:
            life = self.executions.lifecycle(t.id)
            if life["task_scheduled"]:
                with_exec.append(t.id)
            if life["result_verified"]:
                verified.append(t.id)
        marks = ",".join("?" * len(ids)) or "NULL"
        ai_unverified = self.conn.execute(
            f"SELECT COUNT(*) FROM memory_entries WHERE trust='ai_unverified' AND (project_id IS NULL OR project_id IN ({marks}))",
            ids).fetchone()[0]
        failed = [t.id for t in tasks if t.status == TaskStatus.FAILED]
        no_criteria = [t.id for t in tasks if not t.acceptance_criteria
                       and t.status not in (TaskStatus.CANCELLED, TaskStatus.COMPLETED)]
        runs = self.conn.execute(f"SELECT * FROM unity_test_runs WHERE project_id IN ({marks})", ids).fetchall()
        return {
            "generated_at": utcnow_iso(),
            "completed_tasks": len(completed),
            "completed_with_execution_record": len(with_exec),
            "completed_with_verified_result": len(verified),
            "completed_without_verification": [t.id for t in completed if t.id not in verified],
            "failed_tasks": failed,
            "tasks_without_acceptance_criteria": no_criteria,
            "ai_unverified_memory_entries": ai_unverified,
            "unity_tests": {"runs": len(runs), "total": sum(r["total"] for r in runs),
                            "passed": sum(r["passed"] for r in runs), "failed": sum(r["failed"] for r in runs)},
            "note": "Verification is a human judgement recorded per execution; 0 verified means none recorded.",
        }

    @staticmethod
    def to_markdown(title: str, report: dict[str, Any]) -> str:
        def render(v: Any, depth: int = 0) -> list[str]:
            pad = "  " * depth
            if isinstance(v, dict):
                out: list[str] = []
                for k, val in v.items():
                    if isinstance(val, (dict, list)) and val:
                        out.append(f"{pad}- **{k}**:")
                        out += render(val, depth + 1)
                    else:
                        out.append(f"{pad}- **{k}**: {val}")
                return out
            if isinstance(v, list):
                return [line for item in v for line in
                        (render(item, depth) if isinstance(item, dict) else [f"{pad}- {item}"])]
            return [f"{pad}{v}"]
        return "\n".join([f"# {title}", "", *render(report)]) + "\n"

    @staticmethod
    def save(name: str, markdown: str, directory: Path) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,80}", name):
            raise ValidationFailed("report name may only contain letters, digits, '_' and '-'")
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{name}.md"
        path.write_text(markdown, encoding="utf-8")
        return path
