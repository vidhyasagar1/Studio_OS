"""Principal-bound reads of project data (deliverables, release plans, quality gates, Unity records).

The underlying services are trusted internal components: their read methods take only a project id. The dashboard must never call
them directly. `ScopedReads` binds a caller and checks project visibility in the BACKEND before any row is read, so authorization
does not depend on which project the page's selector chose to show. A caller who cannot view the project gets `PermissionDenied`
(and an audited `project.access_denied` event), whatever ids they pass. Signed-out callers (`None`) may read legacy `open`
projects only, like every other read path. A test forbids dashboard views from using the raw services."""
from __future__ import annotations

from typing import Optional

from ..core.exceptions import PermissionDenied


class ScopedReads:
    def __init__(self, orch, principal):
        self.o, self.principal = orch, principal

    # ---------------------------------------------------------------- guard
    def _view(self, project_id: int) -> int:
        if project_id not in self.o.access.visible_project_ids(self.principal, [project_id]):
            if self.principal is not None:
                self.o.access.require(self.principal, project_id, "view")        # raises + audits the denial
            raise PermissionDenied(f"project {project_id} is not visible to a signed-out caller")
        return project_id

    # ---------------------------------------------------------- deliverables
    def deliverables(self, project_id: int, status: Optional[str] = None, type: Optional[str] = None) -> list:
        return self.o.deliverables.list(self._view(project_id), status, type)

    def deliverable_versions(self, deliverable_id: int) -> list:
        self._view(self.o.deliverables.get(deliverable_id).project_id)
        return self.o.deliverables.versions(deliverable_id)

    def deliverable_reviews(self, deliverable_id: int) -> list:
        self._view(self.o.deliverables.get(deliverable_id).project_id)
        return self.o.deliverables.reviews(deliverable_id)

    def unaccepted_completed_tasks(self, project_id: int) -> list:
        return self.o.deliverables.unaccepted_completed_tasks(self._view(project_id))

    # --------------------------------------------------------------- releases
    def releases(self, project_id: int) -> list:
        return self.o.releases.list(self._view(project_id))

    def release_readiness(self, plan_id: int) -> dict:
        self._view(self.o.releases.get(plan_id).project_id)
        return self.o.releases.readiness(plan_id)

    # ---------------------------------------------------------------- quality
    def quality_status(self, project_id: int) -> list:
        return self.o.quality.status(self._view(project_id))

    # ------------------------------------------------------------------ unity
    def unity_project(self, project_id: int):
        return self.o.unity_registry.find(self._view(project_id))

    def unity_assets(self, project_id: int, status: Optional[str] = None) -> list:
        return self.o.unity_registry.assets(self._view(project_id), status)

    def unity_runs(self, project_id: int, kind: Optional[str] = None) -> list:
        return self.o.unity_runner.runs(self._view(project_id), kind)

    def unity_builds(self, project_id: int) -> list:
        return self.o.unity.builds(self._view(project_id))

    def unity_test_runs(self, project_id: int) -> list:
        return self.o.unity.test_runs(self._view(project_id))

    # --------------------------------------------------------------- recovery
    def failure_report(self, project_id: int) -> dict:
        return self.o.recovery.failure_report(self._view(project_id))

    def partial_work(self, project_id: int) -> list:
        return self.o.recovery.partial_work(self._view(project_id))

    def checkpoints(self, project_id: int, limit: int = 50) -> list:
        return self.o.recovery.checkpoints(self._view(project_id), limit)

    def validate_checkpoint(self, checkpoint_id: int) -> dict:
        row = self.o.conn.execute("SELECT project_id FROM checkpoints WHERE id=?", (checkpoint_id,)).fetchone()
        if row is not None:
            self._view(row[0])
        return self.o.recovery.validate_checkpoint(checkpoint_id)

    def inspect_failed_task(self, task_id: int) -> dict:
        row = self.o.conn.execute("SELECT project_id FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise PermissionDenied(f"task {task_id} is not visible")
        self._view(row[0])
        return self.o.recovery.inspect_failed_task(task_id)

    # ----------------------------------------------------------------- helpers
    def _view_run(self, run_id: int) -> int:
        return self._view(self.o.workflows.get_run(run_id).project_id)

    def _view_task(self, task_id: int) -> int:
        row = self.o.conn.execute("SELECT project_id FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise PermissionDenied(f"task {task_id} is not visible")
        return self._view(row[0])

    # ------------------------------------------------------------------ budget
    def budget_summary(self, project_id: int):
        return self.o.budget.summary(self._view(project_id))

    def budget_report(self, project_id: int) -> dict:
        return self.o.budget.report(self._view(project_id))

    def budget_reservations(self, project_id: int, status: Optional[str] = None) -> list:
        return self.o.budget.reservations(self._view(project_id), status)

    def budget_entries(self, project_id: int) -> list:
        return self.o.budget.entries(self._view(project_id))

    def budget_allocations(self, project_id: int) -> list:
        return self.o.budget.allocations(self._view(project_id))

    def budget_rejections(self, project_id: int) -> list:               # project id is REQUIRED: None would list every project
        return self.o.budget.rejections(self._view(project_id))

    def budget_usage_records(self, project_id: int) -> list:
        return self.o.budget.usage_records(self._view(project_id))

    def finance(self, project_id: int) -> dict:
        return self.o.insights.finance(self._view(project_id))

    # --------------------------------------------------------------- workflows
    def workflow_runs(self, project_id: int) -> list:                    # project id is REQUIRED: None would list every project
        return self.o.workflows.list_runs(self._view(project_id))

    def workflow_progress(self, run_id: int) -> dict:
        self._view_run(run_id)
        return self.o.workflows.progress(run_id)

    def workflow_outcomes(self, run_id: int) -> list:
        self._view_run(run_id)
        return self.o.workflows.outcomes(run_id)

    def workflow_checkpoints(self, run_id: int) -> list:
        self._view_run(run_id)
        return self.o.workflows.checkpoints(run_id)

    def workflow_events(self, run_id: int) -> list:
        self._view_run(run_id)
        return self.o.workflows.events_for(run_id)

    # ------------------------------------------------- scheduler, executions, director
    def scheduler_decisions(self, project_id: int, limit: int = 100) -> list:
        return self.o.scheduler.decisions(project_id=self._view(project_id), limit=limit)

    def task_executions(self, task_id: int) -> list:
        self._view_task(task_id)
        return self.o.executions.list_for_task(task_id)

    def task_lifecycle(self, task_id: int) -> dict:
        self._view_task(task_id)
        return self.o.executions.lifecycle(task_id)

    def director_report(self, project_id: int) -> dict:
        return self.o.director.studio_report(self._view(project_id))

    # ---------------------------------------------------------- project records
    def milestones(self, project_id: int) -> list:
        return self.o.projects.milestones(self._view(project_id))

    def members(self, project_id: int) -> list:
        return self.o.access.members(self._view(project_id))

    def membership_history(self, project_id: int) -> list:
        return self.o.access.history(self._view(project_id))

    def project_health(self, project_id: int) -> dict:
        return self.o.insights.project_health(self._view(project_id))

    # ------------------------------------------- agent history and memory review queue
    def agent_executions(self, agent_id: str, limit: int = 25) -> list[dict]:
        """An agent's execution history, limited to tasks of projects the caller may view (the agent itself is studio-wide)."""
        vis = sorted(self.o.insights.visible_project_ids(self.principal))
        if not vis:
            return []
        marks = ",".join("?" for _ in vis)
        rows = self.o.conn.execute(
            f"SELECT e.id,e.task_id,e.provider,e.status,e.ai_executed,e.verified,e.created_at FROM executions e "
            f"JOIN tasks t ON t.id=e.task_id WHERE e.agent_id=? AND t.project_id IN ({marks}) ORDER BY e.id DESC LIMIT ?",
            (agent_id, *vis, max(1, min(limit, 500)))).fetchall()
        return [dict(r) for r in rows]

    def memory_due_for_review(self, project_id: Optional[int] = None) -> list:
        """Entries due for review that the caller may see: studio-wide entries and entries of visible projects only
        (with project_id None the raw query returns every project's entries)."""
        if self.principal is None:
            return []
        vis = self.o.insights.visible_project_ids(self.principal)
        if project_id is not None:
            self._view(project_id)
        return [e for e in self.o.memory.due_for_review(project_id=project_id)
                if e.scope.value == "studio" or (e.scope.value == "project" and e.project_id in vis)]

    # ------------------------------------------------- provider activation and membership transition (project-bound reads)
    def provider_readiness(self, provider: str, project_id: int) -> dict:
        return self.o.provider_activation.readiness(provider, self._view(project_id))

    def active_activation(self, project_id: int, provider: str):
        return self.o.provider_activation.active_activation(self._view(project_id), provider)

    def transition_report(self, project_id: int) -> dict:
        return self.o.access.transition_report(self._view(project_id))
