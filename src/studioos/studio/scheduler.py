"""Deterministic work scheduler: decides what is next. It never runs anything or sets timers."""
from __future__ import annotations

from datetime import date
from typing import Optional

from ..core.models import PRIORITY_RANK, Task, TaskStatus
from ..tasks.task_manager import TaskManager

ACTIONABLE = (TaskStatus.ASSIGNED, TaskStatus.READY, TaskStatus.REVISION_REQUIRED)


class Scheduler:
    def __init__(self, tasks: TaskManager):
        self.tasks = tasks

    def next_actions(self, project_id: Optional[int] = None, limit: int = 20) -> list[Task]:
        """Actionable tasks ordered by priority, then due date (undated last), then id."""
        items: list[Task] = []
        for st in ACTIONABLE:
            items += self.tasks.list_tasks(project_id=project_id, status=st)
        items.sort(key=lambda t: (PRIORITY_RANK[t.priority], t.due_date is None, t.due_date or "", t.id))
        return items[:max(1, limit)]

    def overdue(self, today: Optional[date] = None, project_id: Optional[int] = None) -> list[Task]:
        cutoff = (today or date.today()).isoformat()
        return self.tasks.list_tasks(project_id=project_id, overdue_before=cutoff)

    def waiting_on_review(self, project_id: Optional[int] = None) -> list[Task]:
        return self.tasks.list_tasks(project_id=project_id, status=TaskStatus.REVIEW)
