"""Task Manager: projects, task CRUD, assignment, search, governed status transitions, history."""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Optional

from ..core.database import like_pattern, transaction, utcnow_iso
from ..core.exceptions import (ApprovalRequired, ConfigurationError, InvalidTransition,
                               NotFoundError, ValidationFailed)
from ..core.identity import Actor, Permission, Principal, actor_name
from ..core.models import (ActionCategory, AgentStatus, Project, Task, TaskHistoryEntry,
                           TaskPriority, TaskStatus, TERMINAL_STATUSES)
from .dependency_manager import DependencyManager
from .task_validator import (can_transition, clean_list, normalize_due_date,
                             validate_for_submission, validate_text_fields)

# approval_category is deliberately NOT updatable here: it is a governance control and can only be
# changed through set_approval_requirement() by a verified human with CHANGE_GOVERNANCE.
_UPDATABLE = {"title", "description", "priority", "acceptance_criteria", "deliverables", "due_date"}
_CHANGEABLE_GATE_STATES = (TaskStatus.DRAFT, TaskStatus.PENDING, TaskStatus.BLOCKED,
                           TaskStatus.READY, TaskStatus.ASSIGNED)


def _task(r: sqlite3.Row) -> Task:
    d = dict(r)
    d["acceptance_criteria"] = json.loads(d["acceptance_criteria"])
    d["deliverables"] = json.loads(d["deliverables"])
    return Task(**d)


class TaskManager:
    def __init__(self, conn: sqlite3.Connection, registry, audit=None, approvals=None, events=None,
                 identity=None):
        self.conn = conn
        self.registry = registry
        self.audit = audit
        self.approvals = approvals
        self.events = events
        self.identity = identity
        self.deps = DependencyManager(conn)

    def _audit(self, actor, action, entity_id, **details):
        if self.audit:
            self.audit.log(actor, action, "task", str(entity_id), category="task", details=details)

    # ------------------------------------------------------------- projects
    def create_project(self, name: str, description: str = "", is_demo: bool = False,
                       unity_path: Optional[str] = None, actor: Actor = "human") -> Project:
        if not name or not name.strip():
            raise ValidationFailed("project name required")
        with transaction(self.conn):
            try:
                cur = self.conn.execute(
                    "INSERT INTO projects (name,description,is_demo,unity_path,created_at) VALUES (?,?,?,?,?)",
                    (name.strip(), description, int(is_demo), unity_path, utcnow_iso()))
            except sqlite3.IntegrityError:
                raise ValidationFailed(f"project '{name.strip()}' already exists") from None
            if self.audit:
                self.audit.log(actor, "project.created", "project", str(cur.lastrowid), category="project",
                               details={"name": name.strip(), "demo": is_demo})
        return self.get_project(cur.lastrowid)

    def get_project(self, project_id: int) -> Project:
        r = self.conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"project {project_id} not found")
        d = dict(r)
        d["is_demo"] = bool(d["is_demo"])
        return Project(**d)

    def list_projects(self) -> list[Project]:
        return [self.get_project(r[0]) for r in self.conn.execute("SELECT id FROM projects ORDER BY id")]

    def set_project_status(self, project_id: int, status: str, actor: str = "human") -> Project:
        if status not in ("active", "on_hold", "archived"):
            raise ValidationFailed(f"invalid project status '{status}'")
        self.get_project(project_id)
        with transaction(self.conn):
            self.conn.execute("UPDATE projects SET status=? WHERE id=?", (status, project_id))
            if self.audit:
                self.audit.log(actor, "project.status_changed", "project", str(project_id),
                               category="project", details={"status": status})
        return self.get_project(project_id)

    # ---------------------------------------------------------------- tasks
    def create_task(self, project_id: int, title: str, description: str = "",
                    priority: TaskPriority = TaskPriority.NORMAL,
                    acceptance_criteria: Optional[list[str]] = None,
                    deliverables: Optional[list[str]] = None, due_date: Optional[str] = None,
                    approval_category: Optional[ActionCategory] = None,
                    assignee_agent_id: Optional[str] = None, actor: Actor = "human") -> Task:
        self.get_project(project_id)
        validate_text_fields(title, description)
        criteria = clean_list(acceptance_criteria, "acceptance criteria")
        delivs = clean_list(deliverables, "deliverables")
        due = normalize_due_date(due_date)
        if assignee_agent_id:
            self._require_active_agent(assignee_agent_id)
        now = utcnow_iso()
        with transaction(self.conn):
            cur = self.conn.execute(
                """INSERT INTO tasks (project_id,title,description,priority,assignee_agent_id,
                   acceptance_criteria,deliverables,due_date,approval_category,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (project_id, title.strip(), description, TaskPriority(priority).value, assignee_agent_id,
                 json.dumps(criteria), json.dumps(delivs), due,
                 approval_category.value if approval_category else None, now, now))
            self.conn.execute(
                "INSERT INTO task_history (task_id,from_status,to_status,actor,note,at) VALUES (?,?,?,?,?,?)",
                (cur.lastrowid, None, TaskStatus.DRAFT.value, actor_name(actor), "created", now))
            self._audit(actor, "task.created", cur.lastrowid, title=title.strip(), project_id=project_id)
        return self.get_task(cur.lastrowid)

    def get_task(self, task_id: int) -> Task:
        r = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"task {task_id} not found")
        return _task(r)

    def list_tasks(self, project_id: Optional[int] = None, status: Optional[TaskStatus] = None,
                   assignee: Optional[str] = None, priority: Optional[TaskPriority] = None,
                   text: Optional[str] = None, overdue_before: Optional[str] = None) -> list[Task]:
        clauses, args = [], []
        for col, val in (("project_id", project_id), ("status", status.value if status else None),
                         ("assignee_agent_id", assignee), ("priority", priority.value if priority else None)):
            if val is not None:
                clauses.append(f"{col}=?")
                args.append(val)
        if text:
            like = like_pattern(text)
            clauses.append("(title LIKE ? ESCAPE '!' OR description LIKE ? ESCAPE '!')")
            args += [like, like]
        if overdue_before:
            clauses.append("due_date IS NOT NULL AND due_date < ? AND status NOT IN ('completed','cancelled')")
            args.append(overdue_before)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.conn.execute(f"SELECT * FROM tasks{where} ORDER BY id", args).fetchall()
        return [_task(r) for r in rows]

    def search(self, text: str, **filters: Any) -> list[Task]:
        return self.list_tasks(text=text, **filters)

    def update_task(self, task_id: int, actor: Actor = "human", **fields: Any) -> Task:
        task = self.get_task(task_id)
        if task.status in TERMINAL_STATUSES:
            raise ValidationFailed(f"task {task_id} is {task.status.value} and cannot be edited")
        if "approval_category" in fields or "gate_approval_id" in fields:
            raise ValidationFailed("approval requirements are protected; a verified human with "
                                   "change_governance must use set_approval_requirement()")
        unknown = set(fields) - _UPDATABLE
        if unknown:
            raise ValidationFailed(f"cannot update fields: {sorted(unknown)}")
        new = task.model_dump()
        new.update(fields)
        validate_text_fields(new["title"], new["description"])
        sets = {
            "title": new["title"].strip(), "description": new["description"],
            "priority": TaskPriority(new["priority"]).value,
            "acceptance_criteria": json.dumps(clean_list(new["acceptance_criteria"], "acceptance criteria")),
            "deliverables": json.dumps(clean_list(new["deliverables"], "deliverables")),
            "due_date": normalize_due_date(new["due_date"]),
            "updated_at": utcnow_iso(),
        }
        with transaction(self.conn):
            self.conn.execute(
                f"UPDATE tasks SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?", [*sets.values(), task_id])
            self._audit(actor, "task.updated", task_id, fields=sorted(fields))
        return self.get_task(task_id)

    def delete_task(self, task_id: int, actor: Actor = "human", approval_id: Optional[int] = None) -> None:
        """Destructive: DRAFT tasks only, and only with an approved DESTRUCTIVE_OP approval."""
        task = self.get_task(task_id)
        if task.status != TaskStatus.DRAFT:
            raise ValidationFailed("only draft tasks can be deleted; cancel others instead")
        if self.approvals is None:
            raise ApprovalRequired("approval manager unavailable; deletion refused")
        if self.deps.dependents(task_id):
            raise ValidationFailed("other tasks depend on this task")
        with transaction(self.conn):
            self.approvals.consume(approval_id, ActionCategory.DESTRUCTIVE_OP)
            self.conn.execute("DELETE FROM task_dependencies WHERE task_id=?", (task_id,))
            self.conn.execute("DELETE FROM task_history WHERE task_id=?", (task_id,))
            self.conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
            self._audit(actor, "task.deleted", task_id, title=task.title, approval_id=approval_id)

    def set_result(self, task_id: int, result: str, actor: Actor = "human") -> Task:
        self.get_task(task_id)
        if len(result) > 100_000:
            raise ValidationFailed("result too long")
        with transaction(self.conn):
            self.conn.execute("UPDATE tasks SET result=?, updated_at=? WHERE id=?",
                              (result, utcnow_iso(), task_id))
            self._audit(actor, "task.result_recorded", task_id, length=len(result))
        return self.get_task(task_id)

    # ----------------------------------------------------------- assignment
    def _require_active_agent(self, agent_id: str) -> None:
        agent = self.registry.get(agent_id)
        if agent.status != AgentStatus.ACTIVE:
            raise ValidationFailed(f"agent '{agent_id}' is not active")

    def assign(self, task_id: int, agent_id: str, actor: Actor = "human") -> Task:
        task = self.get_task(task_id)
        if task.status in (TaskStatus.IN_PROGRESS, TaskStatus.REVIEW, TaskStatus.COMPLETED,
                           TaskStatus.CANCELLED):
            raise ValidationFailed(f"cannot reassign a task that is {task.status.value}")
        self._require_active_agent(agent_id)
        with transaction(self.conn):
            self.conn.execute("UPDATE tasks SET assignee_agent_id=?, updated_at=? WHERE id=?",
                              (agent_id, utcnow_iso(), task_id))
            self._audit(actor, "task.assigned", task_id, agent=agent_id)
            if task.status == TaskStatus.READY:
                self.transition(task_id, TaskStatus.ASSIGNED, actor, f"assigned to {agent_id}")
        return self.get_task(task_id)

    # ---------------------------------------------------------- transitions
    def submit(self, task_id: int, actor: Actor = "human") -> Task:
        t = self.get_task(task_id)
        validate_for_submission(t.title, t.acceptance_criteria)
        return self.transition(task_id, TaskStatus.PENDING, actor, "submitted")

    def _identity(self):
        if self.identity is None:
            raise ConfigurationError("TaskManager has no IdentityService; governed task operations are disabled")
        return self.identity

    def transition(self, task_id: int, new: TaskStatus, actor: Actor, note: str = "",
                   approval_id: Optional[int] = None) -> Task:
        """Move a task. Governance is enforced here, at the execution boundary:
        * review outcomes (completed / revision_required) need a VERIFIED human with review_tasks
        * starting a gated task consumes a valid, unrevoked approval of the task's category
        """
        new = TaskStatus(new)
        task = self.get_task(task_id)
        if not can_transition(task.status, new):
            raise InvalidTransition(f"{task.status.value} -> {new.value} is not allowed")
        if new in (TaskStatus.READY, TaskStatus.ASSIGNED, TaskStatus.IN_PROGRESS):
            unmet = self.deps.unmet(task_id)
            if unmet:
                raise InvalidTransition(f"task {task_id} has unmet dependencies {unmet}")
        if new in (TaskStatus.ASSIGNED, TaskStatus.IN_PROGRESS) and not task.assignee_agent_id:
            raise ValidationFailed(f"task {task_id} needs an assignee")
        if task.status == TaskStatus.REVIEW and new in (TaskStatus.COMPLETED, TaskStatus.REVISION_REQUIRED):
            self._identity().require_human(actor, Permission.REVIEW_TASKS)
        with transaction(self.conn):
            gate_id: Optional[int] = None
            if new == TaskStatus.IN_PROGRESS:
                self._require_active_agent(task.assignee_agent_id)
                if task.approval_category is not None:
                    if self.approvals is None:
                        raise ApprovalRequired("approval manager unavailable; gated task cannot start")
                    if task.status == TaskStatus.REVISION_REQUIRED and \
                            self.approvals.is_valid_gate(task.gate_approval_id, task.approval_category):
                        gate_id = task.gate_approval_id          # original, still-valid approval
                    else:
                        gate_id = self.approvals.consume(approval_id, task.approval_category).id
            self._set_status(task, new, actor, note, gate_id)
        return self.get_task(task_id)

    def _set_status(self, task: Task, new: TaskStatus, actor: Actor, note: str,
                    gate_approval_id: Optional[int] = None) -> None:
        now, name = utcnow_iso(), actor_name(actor)
        if gate_approval_id is not None:
            self.conn.execute("UPDATE tasks SET status=?, updated_at=?, gate_approval_id=? WHERE id=?",
                              (new.value, now, gate_approval_id, task.id))
        else:
            self.conn.execute("UPDATE tasks SET status=?, updated_at=? WHERE id=?", (new.value, now, task.id))
        self.conn.execute(
            "INSERT INTO task_history (task_id,from_status,to_status,actor,note,at) VALUES (?,?,?,?,?,?)",
            (task.id, task.status.value, new.value, name, note, now))
        self._audit(actor, "task.status_changed", task.id, from_status=task.status.value,
                    to_status=new.value, note=note, gate_approval_id=gate_approval_id)
        if self.events:
            self.events.publish("task.status_changed", {
                "task_id": task.id, "project_id": task.project_id,
                "from": task.status.value, "to": new.value, "actor": name})

    def set_approval_requirement(self, task_id: int, category: Optional[ActionCategory],
                                 principal: Principal, reason: str) -> Task:
        """The ONLY way to add, change or remove a task's approval gate (owner-level governance action).

        Allowed only before work starts. Audited with the verified principal and old/new values.
        A database trigger additionally blocks any other code path from altering the column."""
        who = self._identity().require_human(principal, Permission.CHANGE_GOVERNANCE)
        if not reason or not reason.strip():
            raise ValidationFailed("a reason is required to change an approval requirement")
        task = self.get_task(task_id)
        if task.status not in _CHANGEABLE_GATE_STATES:
            raise ValidationFailed(f"approval requirement can only change before work starts "
                                   f"(task is {task.status.value})")
        new = ActionCategory(category) if category is not None else None
        if new == task.approval_category:
            return task
        with transaction(self.conn):
            self.conn.execute("INSERT INTO governance_unlock (task_id) VALUES (?)", (task_id,))
            self.conn.execute(
                "UPDATE tasks SET approval_category=?, gate_approval_id=NULL, updated_at=? WHERE id=?",
                (new.value if new else None, utcnow_iso(), task_id))
            self.conn.execute("DELETE FROM governance_unlock WHERE task_id=?", (task_id,))
            self._audit(who, "task.approval_requirement_changed", task_id,
                        from_category=task.approval_category.value if task.approval_category else None,
                        to_category=new.value if new else None, reason=reason.strip(),
                        weakened=new is None)
        return self.get_task(task_id)

    def history(self, task_id: int) -> list[TaskHistoryEntry]:
        self.get_task(task_id)
        return [TaskHistoryEntry(**dict(r)) for r in self.conn.execute(
            "SELECT * FROM task_history WHERE task_id=? ORDER BY id", (task_id,))]

    # ---------------------------------------------------------- dependencies
    def add_dependency(self, task_id: int, depends_on_id: int, actor: Actor = "human") -> None:
        task = self.get_task(task_id)
        if task.status in TERMINAL_STATUSES | {TaskStatus.IN_PROGRESS, TaskStatus.REVIEW}:
            raise ValidationFailed(f"cannot add dependencies to a {task.status.value} task")
        self.deps.add(task_id, depends_on_id)
        self._audit(actor, "task.dependency_added", task_id, depends_on=depends_on_id)

    def remove_dependency(self, task_id: int, depends_on_id: int, actor: Actor = "human") -> None:
        self.deps.remove(task_id, depends_on_id)
        self._audit(actor, "task.dependency_removed", task_id, depends_on=depends_on_id)

    def refresh(self, project_id: int, actor: Actor = "system:workflow") -> list[Task]:
        """Auto-block on failed deps, unblock recovered ones, promote satisfied tasks. Returns promoted."""
        promoted: list[Task] = []
        for t in self.list_tasks(project_id=project_id, status=TaskStatus.PENDING):
            bad = self.deps.failed_or_cancelled(t.id)
            if bad:
                self.transition(t.id, TaskStatus.BLOCKED, actor, f"auto-blocked: dependency {bad} failed/cancelled")
        for t in self.list_tasks(project_id=project_id, status=TaskStatus.BLOCKED):
            last = self.history(t.id)[-1]
            if last.note.startswith("auto-blocked") and not self.deps.failed_or_cancelled(t.id):
                self.transition(t.id, TaskStatus.PENDING, actor, "auto-unblocked: dependencies recovered")
        for t in self.list_tasks(project_id=project_id, status=TaskStatus.PENDING):
            if not self.deps.unmet(t.id):
                self.transition(t.id, TaskStatus.READY, actor, "dependencies satisfied")
                if t.assignee_agent_id:
                    self.transition(t.id, TaskStatus.ASSIGNED, actor, "auto-assigned (agent preset)")
                promoted.append(self.get_task(t.id))
        return promoted
