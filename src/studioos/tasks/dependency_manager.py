"""Task dependency graph with circular-dependency detection."""
from __future__ import annotations

import sqlite3

from ..core.database import transaction
from ..core.exceptions import DependencyCycle, NotFoundError, ValidationFailed


class DependencyManager:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def _project_of(self, task_id: int) -> int:
        r = self.conn.execute("SELECT project_id FROM tasks WHERE id=?", (task_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"task {task_id} not found")
        return r[0]

    def direct(self, task_id: int) -> list[int]:
        return [r[0] for r in self.conn.execute(
            "SELECT depends_on_id FROM task_dependencies WHERE task_id=? ORDER BY 1", (task_id,))]

    def dependents(self, task_id: int) -> list[int]:
        return [r[0] for r in self.conn.execute(
            "SELECT task_id FROM task_dependencies WHERE depends_on_id=? ORDER BY 1", (task_id,))]

    def reachable(self, start: int, target: int) -> bool:
        """True if `target` is reachable from `start` by following dependencies."""
        seen, stack = set(), [start]
        while stack:
            cur = stack.pop()
            if cur == target:
                return True
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(self.direct(cur))
        return False

    def add(self, task_id: int, depends_on_id: int) -> None:
        if task_id == depends_on_id:
            raise DependencyCycle("a task cannot depend on itself")
        if self._project_of(task_id) != self._project_of(depends_on_id):
            raise ValidationFailed("dependencies must be within the same project")
        if self.reachable(depends_on_id, task_id):
            raise DependencyCycle(f"dependency {task_id} -> {depends_on_id} would create a cycle")
        with transaction(self.conn):
            self.conn.execute("INSERT OR IGNORE INTO task_dependencies (task_id,depends_on_id) VALUES (?,?)",
                              (task_id, depends_on_id))

    def remove(self, task_id: int, depends_on_id: int) -> None:
        with transaction(self.conn):
            self.conn.execute("DELETE FROM task_dependencies WHERE task_id=? AND depends_on_id=?",
                              (task_id, depends_on_id))

    def unmet(self, task_id: int) -> list[int]:
        rows = self.conn.execute(
            """SELECT d.depends_on_id FROM task_dependencies d JOIN tasks t ON t.id=d.depends_on_id
               WHERE d.task_id=? AND t.status <> 'completed' ORDER BY 1""", (task_id,))
        return [r[0] for r in rows]

    def failed_or_cancelled(self, task_id: int) -> list[int]:
        rows = self.conn.execute(
            """SELECT d.depends_on_id FROM task_dependencies d JOIN tasks t ON t.id=d.depends_on_id
               WHERE d.task_id=? AND t.status IN ('failed','cancelled') ORDER BY 1""", (task_id,))
        return [r[0] for r in rows]

    def edges(self, project_id: int) -> list[tuple[int, int]]:
        rows = self.conn.execute(
            """SELECT d.task_id, d.depends_on_id FROM task_dependencies d
               JOIN tasks t ON t.id=d.task_id WHERE t.project_id=? ORDER BY 1,2""", (project_id,))
        return [(r[0], r[1]) for r in rows]

    def topological_order(self, project_id: int) -> list[int]:
        """Task ids ordered so every task appears after its dependencies."""
        ids = [r[0] for r in self.conn.execute("SELECT id FROM tasks WHERE project_id=? ORDER BY id", (project_id,))]
        deps = {i: set(self.direct(i)) for i in ids}
        order, done = [], set()
        while len(order) < len(ids):
            layer = [i for i in ids if i not in done and deps[i] <= done]
            if not layer:
                raise DependencyCycle("cycle detected in project dependencies")
            order.extend(layer)
            done.update(layer)
        return order
