"""Structured agent-to-agent communication. Every message is recorded (append-only) and audited.

Messages carry information and references; they never change task, workflow, budget or approval state.
Delegation is the only action with an effect, and it goes THROUGH the task manager (create + submit a
normal task), so dependency, approval and permission rules still apply.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Optional

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import NotFoundError, PermissionDenied, ValidationFailed
from ..core.models import AgentMessage, Task, TaskStatus
from ..core.permissions import AgentPermission

KINDS = ("request", "response", "delegation", "status", "error")
MAX_SUBJECT, MAX_BODY, MAX_REFS, MAX_REF_LEN = 200, 20_000, 50, 300


def _msg(r: sqlite3.Row) -> AgentMessage:
    d = dict(r)
    d["context_refs"] = json.loads(d["context_refs"])
    d["deliverable_refs"] = json.loads(d["deliverable_refs"])
    return AgentMessage(**d)


def _refs(items, what: str) -> list[str]:
    items = list(items or [])
    if len(items) > MAX_REFS or any((not isinstance(i, str)) or not i.strip() or len(i) > MAX_REF_LEN for i in items):
        raise ValidationFailed(f"{what}: up to {MAX_REFS} non-empty strings of at most {MAX_REF_LEN} characters")
    return [i.strip() for i in items]


class AgentMessaging:
    def __init__(self, conn: sqlite3.Connection, agents, tasks, identity, audit=None):
        self.conn, self.agents, self.tasks, self.identity, self.audit = conn, agents, tasks, identity, audit

    # ------------------------------------------------------------------ send
    def send(self, principal, kind: str, to_agent: str, subject: str, body: str = "", *,
             project_id: Optional[int] = None, task_id: Optional[int] = None, context_refs=None,
             deliverable_refs=None, in_reply_to: Optional[int] = None, correlation_id: Optional[str] = None,
             _created_task_id: Optional[int] = None) -> AgentMessage:
        sender = self.identity.require_agent(principal)          # only a verified AGENT principal can send
        self.agents.require_permission(sender, AgentPermission.READ_PROJECT)
        if kind not in KINDS:
            raise ValidationFailed(f"kind must be one of {KINDS}")
        if sender == to_agent:
            raise ValidationFailed("an agent cannot message itself")
        recipient = self.agents.get(to_agent)                      # NotFoundError for unknown recipients
        if recipient.status.value != "active":
            raise ValidationFailed(f"recipient '{to_agent}' is not active")
        if not subject.strip() or len(subject) > MAX_SUBJECT or len(body) > MAX_BODY:
            raise ValidationFailed("a subject (<=200 chars) is required; body <=20000 chars")
        ctx, deliv = _refs(context_refs, "context_refs"), _refs(deliverable_refs, "deliverable_refs")
        if task_id is not None:
            task = self.tasks.get_task(task_id)
            if project_id is not None and project_id != task.project_id:
                raise ValidationFailed("task does not belong to the given project (project boundary)")
            project_id = task.project_id
        elif project_id is not None:
            self.tasks.get_project(project_id)
        if kind in ("response", "error") and in_reply_to is None:
            raise ValidationFailed(f"a {kind} message must reference the message it answers (in_reply_to)")
        if in_reply_to is not None:
            orig = self.get(in_reply_to)
            if orig.to_agent != sender:
                raise PermissionDenied("you can only reply to messages addressed to you")
            if orig.from_agent != to_agent:
                raise ValidationFailed("a reply must go back to the original sender")
            correlation_id = orig.correlation_id
        correlation_id = correlation_id or uuid.uuid4().hex
        with transaction(self.conn):
            cur = self.conn.execute(
                """INSERT INTO agent_messages (correlation_id,kind,from_agent,to_agent,project_id,task_id,subject,body,
                   context_refs,deliverable_refs,in_reply_to,created_task_id,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (correlation_id, kind, sender, to_agent, project_id, task_id, subject.strip(), body,
                 json.dumps(ctx), json.dumps(deliv), in_reply_to, _created_task_id, utcnow_iso()))
            if self.audit:
                self.audit.log(principal, f"agent.message.{kind}", "agent_message", str(cur.lastrowid),
                               category="agent", details={"to": to_agent, "task_id": task_id,
                                                          "correlation": correlation_id}, project_id=project_id)
        return self.get(cur.lastrowid)

    # -------------------------------------------------------------- delegation
    def delegate(self, principal, to_agent: str, parent_task_id: int, title: str, description: str,
                 acceptance_criteria: list[str]) -> tuple[AgentMessage, Task]:
        """Create a normal sub-task for another agent THROUGH the task manager, and record the delegation."""
        sender = self.identity.require_agent(principal)
        self.agents.require_permission(sender, AgentPermission.UPDATE_TASKS)
        parent = self.tasks.get_task(parent_task_id)
        if parent.assignee_agent_id != sender:
            raise PermissionDenied("an agent can only delegate from a task assigned to it")
        if parent.status not in (TaskStatus.ASSIGNED, TaskStatus.IN_PROGRESS, TaskStatus.REVISION_REQUIRED):
            raise ValidationFailed(f"cannot delegate from a {parent.status.value} task")
        if to_agent == sender:
            raise ValidationFailed("an agent cannot delegate to itself")
        with transaction(self.conn):
            sub = self.tasks.create_task(parent.project_id, title, description=f"{description}\n\n(delegated from task "
                                         f"#{parent_task_id} by {sender})", priority=parent.priority,
                                         acceptance_criteria=acceptance_criteria, assignee_agent_id=to_agent,
                                         actor=principal)
            # the delegator is not the assignee of the new sub-task, so trusted infrastructure submits it
            self.tasks.submit(sub.id, self.identity.issue_system("messaging"))
            self.tasks.refresh(parent.project_id)
            msg = self.send(principal, "delegation", to_agent, title, description, task_id=parent_task_id,
                            deliverable_refs=[], _created_task_id=sub.id)
        return msg, self.tasks.get_task(sub.id)

    # ------------------------------------------------------------------ reads
    def get(self, message_id: int) -> AgentMessage:
        r = self.conn.execute("SELECT * FROM agent_messages WHERE id=?", (message_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"message {message_id} not found")
        return _msg(r)

    access = None            # ProjectAccess, injected by the orchestrator

    def visible_messages(self, principal, agent_id: str, direction: str = "inbox", limit: int = 50) -> list[AgentMessage]:
        """Messages of one agent that a verified person may read: only those that belong to a project the person can at least view.
        Studio-level messages (no project) are not shown. Used by the dashboard; `inbox`/`sent` stay raw for trusted components."""
        p = self.identity.verify(principal)
        if direction not in ("inbox", "sent"):
            raise ValidationFailed("direction must be 'inbox' or 'sent'")
        self.agents.get(agent_id)
        rows = self.inbox(agent_id, limit=limit) if direction == "inbox" else self.sent(agent_id, limit=limit)
        if self.access is None:
            raise PermissionDenied("project access is not wired: refusing to show messages")
        ids = sorted({m.project_id for m in rows if m.project_id is not None})
        allowed = set(self.access.visible_project_ids(p, ids)) if ids else set()
        return [m for m in rows if m.project_id in allowed]

    def inbox(self, agent_id: str, kind: Optional[str] = None, limit: int = 50) -> list[AgentMessage]:
        q, args = "SELECT * FROM agent_messages WHERE to_agent=?", [agent_id]
        if kind:
            q, args = q + " AND kind=?", [*args, kind]
        return [_msg(r) for r in self.conn.execute(q + " ORDER BY id DESC LIMIT ?", [*args, max(1, min(limit, 500))])]

    def sent(self, agent_id: str, limit: int = 50) -> list[AgentMessage]:
        return [_msg(r) for r in self.conn.execute(
            "SELECT * FROM agent_messages WHERE from_agent=? ORDER BY id DESC LIMIT ?", (agent_id, max(1, min(limit, 500))))]

    def thread(self, correlation_id: str) -> list[AgentMessage]:
        return [_msg(r) for r in self.conn.execute(
            "SELECT * FROM agent_messages WHERE correlation_id=? ORDER BY id", (correlation_id,))]
