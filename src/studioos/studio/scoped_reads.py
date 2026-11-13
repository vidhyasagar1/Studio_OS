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
