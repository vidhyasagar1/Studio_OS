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

    def studio_report(self) -> dict[str, Any]:
        agents = self.agents.list()
        return {
            "generated_at": utcnow_iso(),
            "agents": {"registered": len(agents),
                       "active": sum(a.status.value == "active" for a in agents)},
            "projects": len(self.tasks.list_projects()),
            "tasks_by_status": self._status_counts(),
            "pending_approvals": len(self.approvals.pending()),
            "workflow_runs": len(self.workflows.list_runs()),
            "executions": self._execution_counts(),
            "audit_entries": self.audit.count(),
        }

    def project_report(self, project_id: int) -> dict[str, Any]:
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

    def quality_report(self, project_id: Optional[int] = None) -> dict[str, Any]:
        """Completion quality: how much 'completed' work has evidence, and what is still unverified."""
        tasks = self.tasks.list_tasks(project_id=project_id)
        completed = [t for t in tasks if t.status == TaskStatus.COMPLETED]
        with_exec, verified = [], []
        for t in completed:
            life = self.executions.lifecycle(t.id)
            if life["task_scheduled"]:
                with_exec.append(t.id)
            if life["result_verified"]:
                verified.append(t.id)
        ai_unverified = self.conn.execute(
            "SELECT COUNT(*) FROM memory_entries WHERE trust='ai_unverified'").fetchone()[0]
        failed = [t.id for t in tasks if t.status == TaskStatus.FAILED]
        no_criteria = [t.id for t in tasks if not t.acceptance_criteria
                       and t.status not in (TaskStatus.CANCELLED, TaskStatus.COMPLETED)]
        q = "SELECT * FROM unity_test_runs"
        args: tuple = ()
        if project_id is not None:
            q, args = q + " WHERE project_id=?", (project_id,)
        runs = self.conn.execute(q, args).fetchall()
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
