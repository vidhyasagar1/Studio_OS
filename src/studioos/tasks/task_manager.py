"""Task Manager: projects, task CRUD, assignment, search, governed status transitions, history."""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Optional

from ..core.database import like_pattern, transaction, utcnow_iso
from ..core.infrastructure import InfrastructureView
from ..core.exceptions import (ApprovalRequired, ConfigurationError, InvalidTransition,
                               NotFoundError, PermissionDenied, ValidationFailed)
from ..core.identity import Actor, Permission, Principal, PrincipalType, actor_name
from ..core.money import to_float
from ..core.models import TaskComment, TaskDeliverable
from ..core.models import (ActionCategory, AgentStatus, Project, Task, TaskHistoryEntry,
                           TaskPriority, TaskStatus, TERMINAL_STATUSES)
from .dependency_manager import DependencyManager
from .task_validator import (MAX_TEXT, MAX_TITLE, can_transition, clean_list, normalize_due_date,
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



def _enum(cls, value, what: str):
    """Convert to an enum, raising the application's ValidationFailed (not a bare ValueError) for unknown values."""
    try:
        return cls(value)
    except ValueError:
        raise ValidationFailed(f"invalid {what} {str(value)[:40]!r}; expected one of "
                               f"{', '.join(m.value for m in cls)}") from None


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

    def _project_of(self, task_id) -> Optional[int]:
        r = self.conn.execute("SELECT project_id FROM tasks WHERE id=?", (task_id,)).fetchone()
        return r[0] if r else None

    def _audit(self, actor, action, entity_id, result: str = "success", **details):
        if self.audit:
            self.audit.log(actor, action, "task", str(entity_id), category="task", details=details,
                           project_id=self._project_of(entity_id), result=result)

    # ------------------------------------------------------------- projects
    def create_project(self, name: str, description: str = "", is_demo: bool = False,
                       unity_path: Optional[str] = None, actor: Actor = "human") -> Project:
        if not name or not name.strip():
            raise ValidationFailed("project name required")
        if len(name) > MAX_TITLE:
            raise ValidationFailed(f"project name longer than {MAX_TITLE} characters")
        if len(description or "") > MAX_TEXT:
            raise ValidationFailed("project description too long")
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
        r = self.conn.execute("SELECT * FROM projects WHERE id=? AND deleted_at IS NULL", (project_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"project {project_id} not found")
        d = dict(r)
        d["is_demo"] = bool(d["is_demo"])
        if d.get("approved_budget_minor") is not None:
            alloc = self.conn.execute("SELECT currency FROM budget_allocations WHERE project_id=? ORDER BY id DESC LIMIT 1",
                                      (project_id,)).fetchone()
            d["approved_budget"] = to_float(d["approved_budget_minor"], alloc["currency"] if alloc else "USD")
        return Project(**d)

    def list_projects(self) -> list[Project]:
        return [self.get_project(r[0]) for r in self.conn.execute("SELECT id FROM projects WHERE deleted_at IS NULL ORDER BY id")]

    policy = None            # injected by the orchestrator
    access = None            # ProjectAccess, injected by the orchestrator

    def set_project_status(self, project_id: int, status: str, actor) -> Project:
        if status not in ("active", "on_hold", "archived"):
            raise ValidationFailed(f"invalid project status '{status}'")
        self.get_project(project_id)
        if self.policy is None:
            raise ConfigurationError("TaskManager has no policy engine; project changes are disabled")
        self.policy.enforce("project", "modify", principal=actor, project_id=project_id, resource="status",
                            attrs={"status_change": True})
        with transaction(self.conn):
            self.conn.execute("UPDATE projects SET status=? WHERE id=?", (status, project_id))
            if self.audit:
                self.audit.log(actor, "project.status_changed", "project", str(project_id),
                               category="project", details={"status": status})
        return self.get_project(project_id)


    # ------------------------------------------------------- service-boundary authorization
    def _deny(self, actor, project_id: int, why: str) -> None:
        if self.audit:
            who = actor if isinstance(actor, Principal) else "unknown"
            self.audit.log(who, "task.access_denied", "project", str(project_id), category="security",
                           project_id=project_id, result="denied", details={"reason": why})
        raise PermissionDenied(why)

    def _authorize(self, project_id: int, actor, action: str, task: Optional[Task] = None) -> Optional[Principal]:
        """Authorization at the service boundary through the central policy table (`PolicyManager.authorize`, action keys in
        `PROJECT_ACTIONS`). Without a policy engine (bare unit-test construction) only the principal is verified."""
        if self.policy is not None:
            return self.policy.authorize(action, actor, project_id, task=task, resource=str(task.id) if task else "")
        return self._identity().verify(actor) if isinstance(actor, Principal) else None

    def _visible(self, principal, project_id: int, task: Optional[Task] = None) -> None:
        """Read check used by every public read. `principal=None` is an anonymous caller (legacy `open` projects only);
        trusted in-process components pass a verified SYSTEM principal via `for_component()`."""
        self._authorize(project_id, principal, "task.read", task)

    # ---------------------------------------------------------------- tasks
    def create_task(self, project_id: int, title: str, description: str = "",
                    priority: TaskPriority = TaskPriority.NORMAL,
                    acceptance_criteria: Optional[list[str]] = None,
                    deliverables: Optional[list[str]] = None, due_date: Optional[str] = None,
                    approval_category: Optional[ActionCategory] = None,
                    assignee_agent_id: Optional[str] = None, actor: Actor = "human") -> Task:
        self.get_project(project_id)
        self._authorize(project_id, actor, "task.create")
        validate_text_fields(title, description)
        _enum(TaskPriority, priority, "priority")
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
                (project_id, title.strip(), description, _enum(TaskPriority, priority, 'priority').value, assignee_agent_id,
                 json.dumps(criteria), json.dumps(delivs), due,
                 approval_category.value if approval_category else None, now, now))
            self.conn.execute(
                "INSERT INTO task_history (task_id,from_status,to_status,actor,note,at) VALUES (?,?,?,?,?,?)",
                (cur.lastrowid, None, TaskStatus.DRAFT.value, actor_name(actor), "created", now))
            self._audit(actor, "task.created", cur.lastrowid, title=title.strip(), project_id=project_id)
        return self._get_task(cur.lastrowid)

    def _get_task(self, task_id: int) -> Task:
        """Unchecked accessor for TaskManager's own use (callers authorize explicitly)."""
        r = self.conn.execute("SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"task {task_id} not found")
        return _task(r)

    def get_task(self, task_id: int, principal=None) -> Task:
        """Read a task. `principal=None` is an anonymous caller: allowed only for legacy `open` projects and refused for
        members-only projects. Trusted in-process components use `for_component(name)` (a verified system principal)."""
        task = self._get_task(task_id)
        self._visible(principal, task.project_id, task)
        return task

    def _list_tasks(self, project_id: Optional[int] = None, status: Optional[TaskStatus] = None,
                   assignee: Optional[str] = None, priority: Optional[TaskPriority] = None,
                   text: Optional[str] = None, overdue_before: Optional[str] = None,
                   include_archived: bool = False) -> list[Task]:
        clauses, args = ["deleted_at IS NULL"], []            # tombstoned (deleted) tasks never appear
        if not include_archived:
            clauses.append("archived_at IS NULL")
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

    def list_tasks(self, project_id: Optional[int] = None, status: Optional[TaskStatus] = None,
                   assignee: Optional[str] = None, priority: Optional[TaskPriority] = None,
                   text: Optional[str] = None, overdue_before: Optional[str] = None,
                   include_archived: bool = False, principal=None) -> list[Task]:
        """List tasks the caller may view. An anonymous caller (None) sees only legacy `open` projects; naming a members-only
        project without a principal is refused. Agents see only their own tasks."""
        if project_id is not None:
            self._visible(principal, project_id)
        tasks = self._list_tasks(project_id, status, assignee, priority, text, overdue_before, include_archived)
        who = self._identity().verify(principal) if principal is not None else None
        ok: dict[int, bool] = {}
        out = []
        for tk in tasks:
            if tk.project_id not in ok:
                ok[tk.project_id] = self.access is None or (
                    self.access.access_mode(tk.project_id) == "open" if who is None
                    else self.access.check(who, tk.project_id, "view") is None)
            if not ok[tk.project_id]:
                continue
            if who is not None and who.type is PrincipalType.AGENT and tk.assignee_agent_id != who.id.split(":", 1)[-1]:
                continue                                  # an agent sees only its own tasks
            out.append(tk)
        return out

    READS = ("get_task", "list_tasks", "search", "history", "comments", "deliverables", "readiness",
             "dependency_graph", "waiting_approval")

    def for_component(self, component: str) -> InfrastructureView:
        """Explicit, narrowly named trusted-infrastructure view of this manager (reads use a verified system principal)."""
        return InfrastructureView(self, component, self.READS, self._identity())

    def search(self, text: str, **filters: Any) -> list[Task]:
        return self.list_tasks(text=text, **filters)

    def update_task(self, task_id: int, actor: Actor = "human", **fields: Any) -> Task:
        task = self._get_task(task_id)
        self._authorize(task.project_id, actor, "task.update", task)
        if task.archived_at:
            raise ValidationFailed(f"task {task_id} is archived and read-only")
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
            "priority": _enum(TaskPriority, new["priority"], "priority").value,
            "acceptance_criteria": json.dumps(clean_list(new["acceptance_criteria"], "acceptance criteria")),
            "deliverables": json.dumps(clean_list(new["deliverables"], "deliverables")),
            "due_date": normalize_due_date(new["due_date"]),
            "updated_at": utcnow_iso(),
        }
        with transaction(self.conn):
            self.conn.execute(
                f"UPDATE tasks SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?", [*sets.values(), task_id])
            self._audit(actor, "task.updated", task_id, fields=sorted(fields))
        return self._get_task(task_id)

    def delete_task(self, task_id: int, actor: Actor = "human", approval_id: Optional[int] = None) -> None:
        """Destructive: DRAFT tasks only, and only with an approved DESTRUCTIVE_OP approval."""
        task = self._get_task(task_id)
        self._authorize(task.project_id, actor, "task.delete", task)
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
        task = self._get_task(task_id)
        self._authorize(task.project_id, actor, "task.update", task)
        if len(result) > 100_000:
            raise ValidationFailed("result too long")
        with transaction(self.conn):
            self.conn.execute("UPDATE tasks SET result=?, updated_at=? WHERE id=?",
                              (result, utcnow_iso(), task_id))
            self._audit(actor, "task.result_recorded", task_id, length=len(result))
        return self._get_task(task_id)

    # ----------------------------------------------------------- assignment
    def _require_active_agent(self, agent_id: str) -> None:
        agent = self.registry.get(agent_id)
        if agent.status != AgentStatus.ACTIVE:
            raise ValidationFailed(f"agent '{agent_id}' is not active")

    def assign(self, task_id: int, agent_id: str, actor: Actor = "human") -> Task:
        task = self._get_task(task_id)
        self._authorize(task.project_id, actor, "task.assign", task)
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
        return self._get_task(task_id)

    # ---------------------------------------------------------- transitions
    def submit(self, task_id: int, actor: Actor = "human") -> Task:
        t = self._get_task(task_id)
        self._authorize(t.project_id, actor, "task.submit", t)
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
        new = _enum(TaskStatus, new, "status")
        task = self._get_task(task_id)
        review_outcome = task.status == TaskStatus.REVIEW and new in (TaskStatus.COMPLETED, TaskStatus.REVISION_REQUIRED)
        if review_outcome:
            self._authorize(task.project_id, actor, "task.review", task)
        else:
            self._authorize(task.project_id, actor, "task.transition", task)
        if task.archived_at:
            raise InvalidTransition(f"task {task_id} is archived and read-only")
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
        return self._get_task(task_id)

    def _set_status(self, task: Task, new: TaskStatus, actor: Actor, note: str,
                    gate_approval_id: Optional[int] = None) -> None:
        now, name = utcnow_iso(), actor_name(actor)
        # Compare-and-set on the status this move was validated against: two concurrent callers that both read
        # the same state must not both apply their move (duplicate history/audit rows, conflicting outcomes).
        if gate_approval_id is not None:
            cur = self.conn.execute("UPDATE tasks SET status=?, updated_at=?, gate_approval_id=? WHERE id=? AND status=?",
                                    (new.value, now, gate_approval_id, task.id, task.status.value))
        else:
            cur = self.conn.execute("UPDATE tasks SET status=?, updated_at=? WHERE id=? AND status=?",
                                    (new.value, now, task.id, task.status.value))
        if cur.rowcount != 1:
            raise InvalidTransition(f"task {task.id} changed while this move was being applied; reload and retry")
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
        task = self._get_task(task_id)
        self._authorize(task.project_id, who, "task.set_gate", task)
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
        return self._get_task(task_id)

    def _history(self, task_id: int) -> list[TaskHistoryEntry]:
        self._get_task(task_id)
        return [TaskHistoryEntry(**dict(r)) for r in self.conn.execute(
            "SELECT * FROM task_history WHERE task_id=? ORDER BY id", (task_id,))]

    def history(self, task_id: int, principal=None) -> list[TaskHistoryEntry]:
        self.get_task(task_id, principal)
        return self._history(task_id)

    # ---------------------------------------------------------- dependencies
    def add_dependency(self, task_id: int, depends_on_id: int, actor: Actor = "human") -> None:
        task = self._get_task(task_id)
        self._authorize(task.project_id, actor, "task.dependency", task)
        other = self._project_of(depends_on_id)
        if other is None:
            raise NotFoundError(f"task {depends_on_id} not found")
        if other != task.project_id:
            if self.audit:
                self.audit.log(actor if isinstance(actor, Principal) else "unknown", "task.access_denied", "task",
                               str(task_id), category="security", project_id=task.project_id, result="denied",
                               details={"reason": "cross-project dependency refused", "other_project": other})
            raise ValidationFailed("dependencies must be within the same project")
        if task.status in TERMINAL_STATUSES | {TaskStatus.IN_PROGRESS, TaskStatus.REVIEW}:
            raise ValidationFailed(f"cannot add dependencies to a {task.status.value} task")
        self.deps.add(task_id, depends_on_id)
        self._audit(actor, "task.dependency_added", task_id, depends_on=depends_on_id)

    def remove_dependency(self, task_id: int, depends_on_id: int, actor: Actor = "human") -> None:
        task = self._get_task(task_id)
        self._authorize(task.project_id, actor, "task.dependency", task)
        self.deps.remove(task_id, depends_on_id)
        self._audit(actor, "task.dependency_removed", task_id, depends_on=depends_on_id)

    def refresh(self, project_id: int, actor: Actor = None) -> list[Task]:
        """Auto-block on failed deps, unblock recovered ones, promote satisfied tasks. Returns promoted.
        Without an actor the system principal `workflow` is used (trusted infrastructure)."""
        if actor is None:
            actor = self._identity().issue_system("workflow")
        self._authorize(project_id, actor, "task.refresh")
        promoted: list[Task] = []
        for t in self._list_tasks(project_id=project_id, status=TaskStatus.PENDING):
            bad = self.deps.failed_or_cancelled(t.id)
            if bad:
                self.transition(t.id, TaskStatus.BLOCKED, actor, f"auto-blocked: dependency {bad} failed/cancelled")
        for t in self._list_tasks(project_id=project_id, status=TaskStatus.BLOCKED):
            last = self._history(t.id)[-1]
            if last.note.startswith("auto-blocked") and not self.deps.failed_or_cancelled(t.id):
                self.transition(t.id, TaskStatus.PENDING, actor, "auto-unblocked: dependencies recovered")
        for t in self._list_tasks(project_id=project_id, status=TaskStatus.PENDING):
            if not self.deps.unmet(t.id):
                self.transition(t.id, TaskStatus.READY, actor, "dependencies satisfied")
                if t.assignee_agent_id:
                    self.transition(t.id, TaskStatus.ASSIGNED, actor, "auto-assigned (agent preset)")
                promoted.append(self._get_task(t.id))
        return promoted

    # ------------------------------------------------------- comments / deliverables
    @staticmethod
    def _author_type(actor: Actor) -> str:
        if isinstance(actor, Principal):
            return {PrincipalType.HUMAN: "user", PrincipalType.AGENT: "agent", PrincipalType.SYSTEM: "system"}[actor.type]
        name = str(actor).lower()
        return "agent" if name.startswith("agent") else "system" if name.startswith("system") else "user"

    def _editable(self, task_id: int) -> Task:
        task = self._get_task(task_id)
        if task.archived_at:
            raise ValidationFailed(f"task {task_id} is archived and read-only")
        return task

    def add_comment(self, task_id: int, body: str, actor: Actor) -> TaskComment:
        """Comments are append-only. A plain-string author is an unverified label (marked in the audit log)."""
        task = self._editable(task_id)
        self._authorize(task.project_id, actor, "task.comment", task)
        if not body or not body.strip() or len(body) > 5000:
            raise ValidationFailed("a comment needs 1-5000 characters")
        with transaction(self.conn):
            cur = self.conn.execute(
                "INSERT INTO task_comments (task_id,author,author_type,body,created_at) VALUES (?,?,?,?,?)",
                (task_id, actor_name(actor), self._author_type(actor), body.strip(), utcnow_iso()))
            self._audit(actor, "task.commented", task_id, comment_id=cur.lastrowid)
        return self._comments(task_id)[-1]

    def _comments(self, task_id: int) -> list[TaskComment]:
        self._get_task(task_id)
        return [TaskComment(**dict(r)) for r in self.conn.execute(
            "SELECT * FROM task_comments WHERE task_id=? ORDER BY id", (task_id,))]

    def comments(self, task_id: int, principal=None) -> list[TaskComment]:
        self.get_task(task_id, principal)
        return self._comments(task_id)

    DELIVERABLE_KINDS = ("document", "code", "asset", "build", "report", "other")

    def attach_deliverable(self, task_id: int, name: str, ref: str, actor: Actor, kind: str = "document") -> TaskDeliverable:
        """Record a REFERENCE to a deliverable (a path inside the project, an execution id, a URL-less label).
        Nothing is read, copied or uploaded, and attaching does not mean the deliverable is accepted."""
        task = self._editable(task_id)
        self._authorize(task.project_id, actor, "task.deliverable", task)
        if task.status in TERMINAL_STATUSES:
            raise ValidationFailed(f"task {task_id} is {task.status.value}; deliverables can no longer be attached")
        if kind not in self.DELIVERABLE_KINDS:
            raise ValidationFailed(f"kind must be one of {self.DELIVERABLE_KINDS}")
        if not name.strip() or len(name) > 200 or not ref.strip() or len(ref) > 500 or any(ord(c) < 32 for c in name + ref):
            raise ValidationFailed("deliverable needs a name (<=200) and a reference (<=500), without control characters")
        with transaction(self.conn):
            try:
                cur = self.conn.execute(
                    "INSERT INTO task_deliverables (task_id,name,ref,kind,added_by,created_at) VALUES (?,?,?,?,?,?)",
                    (task_id, name.strip(), ref.strip(), kind, actor_name(actor), utcnow_iso()))
            except sqlite3.IntegrityError:
                raise ValidationFailed(f"deliverable '{name.strip()}' is already attached to task {task_id}") from None
            self._audit(actor, "task.deliverable_attached", task_id, name=name.strip(), kind=kind)
        return self._deliverables(task_id)[-1] if cur else None

    def _deliverables(self, task_id: int) -> list[TaskDeliverable]:
        return [TaskDeliverable(**dict(r)) for r in self.conn.execute(
            "SELECT * FROM task_deliverables WHERE task_id=? ORDER BY id", (task_id,))]

    def deliverables(self, task_id: int, principal=None) -> list[TaskDeliverable]:
        self.get_task(task_id, principal)
        return self._deliverables(task_id)

    # ------------------------------------------------------- reassign / priority / archive
    def reassign(self, task_id: int, agent_id: str, actor: Actor, reason: str) -> Task:
        task = self._editable(task_id)
        self._authorize(task.project_id, actor, "task.assign", task)
        if not task.assignee_agent_id:
            raise ValidationFailed("task has no assignee; use assign()")
        if not reason or not reason.strip():
            raise ValidationFailed("a reason is required to reassign a task")
        previous = task.assignee_agent_id
        with transaction(self.conn):
            result = self.assign(task_id, agent_id, actor)
            self.add_comment(task_id, f"reassigned from {previous} to {agent_id}: {reason.strip()}", actor)
            self._audit(actor, "task.reassigned", task_id, from_agent=previous, to_agent=agent_id, reason=reason.strip())
        return result

    def set_priority(self, task_id: int, priority: TaskPriority, actor: Actor) -> Task:
        return self.update_task(task_id, actor, priority=_enum(TaskPriority, priority, "priority"))

    def archive_task(self, task_id: int, principal: Principal, reason: str) -> Task:
        """Soft-delete a FINISHED task (completed / cancelled / failed). Needs a verified human; nothing is erased."""
        who = self._identity().require_human(principal, Permission.OPERATE)
        task = self._get_task(task_id)
        self._authorize(task.project_id, who, "task.archive", task)
        if task.archived_at:
            raise ValidationFailed(f"task {task_id} is already archived")
        if task.status not in (TaskStatus.COMPLETED, TaskStatus.CANCELLED, TaskStatus.FAILED):
            raise ValidationFailed(f"only finished tasks can be archived (task is {task.status.value})")
        if not reason or not reason.strip():
            raise ValidationFailed("a reason is required to archive a task")
        with transaction(self.conn):
            self.conn.execute("UPDATE tasks SET archived_at=?, archived_by=? WHERE id=?", (utcnow_iso(), who.id, task_id))
            self._audit(who, "task.archived", task_id, reason=reason.strip())
        return self._get_task(task_id)

    # ------------------------------------------------------- readiness / graph
    def _readiness(self, task_id: int) -> dict:
        task = self._get_task(task_id)
        unmet, bad = self.deps.unmet(task_id), self.deps.failed_or_cancelled(task_id)
        reasons = []
        if unmet:
            reasons.append(f"waiting for dependencies {unmet}")
        if bad:
            reasons.append(f"dependencies {bad} failed or were cancelled")
        if task.status == TaskStatus.BLOCKED:
            reasons.append("task is blocked")
        if task.archived_at:
            reasons.append("task is archived")
        if not task.assignee_agent_id and task.status in (TaskStatus.READY, TaskStatus.PENDING):
            reasons.append("task has no assignee")
        return {"task_id": task_id, "ready": not reasons and task.status in (
            TaskStatus.PENDING, TaskStatus.READY, TaskStatus.ASSIGNED), "unmet": unmet, "blocked_by": bad,
            "reasons": reasons}

    def readiness(self, task_id: int, principal=None) -> dict:
        self.get_task(task_id, principal)
        return self._readiness(task_id)

    def dependency_graph(self, project_id: int, principal=None) -> dict:
        """Data for visualising the dependency DAG: nodes, edges, and which tasks are ready / blocked."""
        tasks = self.list_tasks(project_id=project_id, principal=principal)
        info = {t.id: self._readiness(t.id) for t in tasks}
        return {"nodes": [{"id": t.id, "title": t.title, "status": t.status.value, "agent": t.assignee_agent_id}
                          for t in tasks],
                "edges": [{"from": b, "to": a} for a, b in self.deps.edges(project_id)],   # prerequisite -> dependent
                "ready": [i for i, r in info.items() if r["ready"]],
                "blocked": [i for i, r in info.items() if r["blocked_by"] or self._get_task(i).status == TaskStatus.BLOCKED],
                "order": self.deps.topological_order(project_id)}

    def waiting_approval(self, project_id: Optional[int] = None, principal=None) -> list[dict]:
        """Gated tasks that cannot start yet, with any pending approval requests linked to them."""
        out = []
        for t in self.list_tasks(project_id=project_id, principal=principal):
            if t.approval_category and t.status in (TaskStatus.READY, TaskStatus.ASSIGNED) and not t.gate_approval_id:
                pend = [r[0] for r in self.conn.execute(
                    "SELECT id FROM approvals WHERE task_id=? AND status='pending'", (t.id,))]
                out.append({"task_id": t.id, "title": t.title, "needs": t.approval_category.value, "pending_approvals": pend})
        return out
