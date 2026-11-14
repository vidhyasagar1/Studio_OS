"""Read-only aggregations for the dashboard (project health, production warnings, finance split, workforce rows).
All values are computed from persisted records only; there are no placeholders or invented metrics. The dashboard
renders these dictionaries and contains no business rules of its own."""
from __future__ import annotations

from typing import Any, Optional

from ..core.models import AgentState, TaskStatus


class StudioInsights:
    def __init__(self, orch):
        self.o = orch

    def _visible(self, principal) -> list:
        """Projects the caller may view (None = signed out: open projects only)."""
        projects = self.o.tasks.list_projects()
        ids = set(self.o.access.visible_project_ids(principal, [p.id for p in projects]))
        return [p for p in projects if p.id in ids]

    # ----------------------------------------------------------- visibility
    def visible_project_ids(self, principal) -> set[int]:
        """Projects the caller may view. `principal=None` (signed out) sees legacy OPEN projects only; members-only projects need
        membership. Every dashboard-facing read model below filters with this, so a trusted internal read can never leak a
        project the caller may not see."""
        return {p.id for p in self._visible(principal)}

    def approvals(self, principal, status=None) -> list:
        """Approvals the caller may see: none when signed out; project-bound ones only for projects the caller may view;
        studio-wide ones (no project) for any signed-in human. Deciding is enforced separately by the approval manager."""
        if principal is None:
            return []
        vis = self.visible_project_ids(principal)
        return [a for a in self.o.approvals.list(status) if a.project_id is None or a.project_id in vis]

    def _audit_project_of(self, e) -> Optional[int]:
        """The project an audit entry is about. Many entries carry no project_id column but name the entity instead
        (`project.created` has entity_id = the project; approval and task events name those rows)."""
        if e.project_id is not None:
            return e.project_id
        table = {"project": "projects", "approval": "approvals", "task": "tasks"}.get(e.entity_type)
        if table == "projects":
            return int(e.entity_id) if str(e.entity_id).isdigit() else None
        if table and str(e.entity_id).isdigit():
            row = self.o.conn.execute(f"SELECT project_id FROM {table} WHERE id=?", (int(e.entity_id),)).fetchone()
            return row[0] if row else None
        pid = e.details.get("project_id") if isinstance(e.details, dict) else None
        return pid if isinstance(pid, int) else None

    def audit_events(self, principal, limit: int = 30, **filters) -> list:
        """Audit entries the caller may see. Nothing when signed out; entries about a project only when the caller may view
        that project; studio-wide entries (agents, operators, policy: no project) for any signed-in human. `filters` are
        AuditManager.query filters (category, action_prefix, ...)."""
        if principal is None:
            return []
        vis = self.visible_project_ids(principal)
        try:                      # the studio owner keeps the administrative history of DELETED projects (who, when, why)
            from ..core.identity import Permission
            self.o.identity.require_human(principal, Permission.MANAGE_OPERATORS)
            vis = vis | {r[0] for r in self.o.conn.execute("SELECT id FROM projects WHERE deleted_at IS NOT NULL")}
        except Exception:
            pass
        out = []
        for e in self.o.audit.query(limit=5000, **filters):
            pid = self._audit_project_of(e)
            if pid is None or pid in vis:
                out.append(e)
                if len(out) >= limit:
                    break
        return out

    def pending_approvals(self, principal) -> list:
        from ..core.models import ApprovalStatus
        return self.approvals(principal, ApprovalStatus.PENDING)

    def next_actions(self, principal, limit: int = 10, project_id: Optional[int] = None) -> list:
        vis = self.visible_project_ids(principal)
        items = [t for t in self.o.scheduler.next_actions(project_id, limit=10_000) if t.project_id in vis]
        return items[:max(1, limit)]

    # --------------------------------------------------------------- projects
    def project_health(self, project_id: int) -> dict[str, Any]:
        """green / amber / red with the concrete reasons. Red = failed work, stalled or unhealthy Unity;
        amber = blocked/overdue/open decisions."""
        o = self.o
        tasks = o.tasks.for_component("insights").list_tasks(project_id=project_id)
        by: dict[str, int] = {}
        for t in tasks:
            by[t.status.value] = by.get(t.status.value, 0) + 1
        overdue = len(o.scheduler.overdue(project_id=project_id))
        red, amber = [], []
        if by.get("failed"):
            red.append(f"{by['failed']} failed task(s)")
        stalled = o.recovery.stalled_tasks(project_id)
        if stalled:
            red.append(f"{len(stalled)} stalled task(s)")
        u = o.unity_registry.find(project_id)
        if u is not None and u.health == "error":
            red.append(f"Unity project unhealthy: {u.health_detail or u.status}")
        if by.get("blocked"):
            amber.append(f"{by['blocked']} blocked task(s)")
        if overdue:
            amber.append(f"{overdue} overdue task(s)")
        waiting = len(o.tasks.for_component("insights").waiting_approval(project_id)) + len(o.deliverables.list(project_id, status="in_review"))
        if waiting:
            amber.append(f"{waiting} decision(s) waiting for a human")
        status = "red" if red else "amber" if amber else "green"
        if not tasks:
            status = "no_data"
        return {"project_id": project_id, "health": status, "reasons": red + amber, "tasks_by_status": by,
                "total": len(tasks), "completed": by.get("completed", 0), "blocked": by.get("blocked", 0)}

    def overview(self, principal=None) -> dict[str, Any]:
        o = self.o
        projects = self._visible(principal)
        health = {p.id: self.project_health(p.id) for p in projects}
        all_tasks = [t for p in projects for t in o.tasks.for_component("insights").list_tasks(project_id=p.id)]
        approved = sum(p.approved_budget or 0 for p in projects)
        actual = 0.0
        reserved = 0.0
        for p in projects:
            s = o.budget.summary(p.id)
            actual += s.actual
            reserved += s.reserved
        vis = {p.id for p in projects}
        decided = [a for a in o.approvals.list() if a.status.value in ("approved", "rejected")
                   and (a.project_id is None or a.project_id in vis)][:8]
        return {
            "studio_name": o.settings.studio_name,
            "active_projects": [p for p in projects if p.status == "active"],
            "health": health,
            "total_tasks": len(all_tasks),
            "completed_tasks": len([t for t in all_tasks if t.status == TaskStatus.COMPLETED]),
            "blocked_tasks": len([t for t in all_tasks if t.status == TaskStatus.BLOCKED]),
            "pending_approvals": len([a for a in o.approvals.pending()
                                      if a.project_id is None or a.project_id in {p.id for p in projects}]),
            "budget": {"approved": approved, "actual": actual, "reserved": reserved,
                       "utilization_pct": round(100 * (actual + reserved) / approved, 1) if approved else None},
            "recent_decisions": [{"id": a.id, "category": a.category.value, "subject": a.subject,
                                  "decision": a.status.value, "by": a.decided_by, "at": a.decided_at} for a in decided],
            "recent_audit": self.audit_events(principal, limit=12),
            "warnings": self.warnings(principal),
        }

    def warnings(self, principal=None) -> list[dict[str, str]]:
        o = self.o
        out: list[dict[str, str]] = []
        if o.identity.operator_count() == 0:
            out.append({"level": "high", "text": "No operators exist: create the first owner with operator-add."})
        for r in o.agents.list_records():
            if r.lifecycle_state == AgentState.ERROR:
                out.append({"level": "high", "text": f"Agent {r.id} is in error: {r.last_error or 'unknown'}"})
        for p in self._visible(principal):
            h = self.project_health(p.id)
            for why in h["reasons"]:
                out.append({"level": "high" if h["health"] == "red" else "medium", "text": f"{p.name}: {why}"})
        st = o.unity_runner.status()
        if not st["operational"]:
            out.append({"level": "info", "text": f"Unity execution unavailable: {st['reason']}"})
        if any(p.is_demo for p in self._visible(principal)):
            out.append({"level": "info", "text": "Demo data is present; it is illustrative and not real production."})
        return out

    # --------------------------------------------------------------- workforce
    def workforce(self, principal) -> list[dict[str, Any]]:
        """One row per agent from persisted state: lifecycle, current task, last execution, provider availability.
        Task titles, task counts and execution history cover only projects the caller may view."""
        o = self.o
        vis = self.visible_project_ids(principal)
        marks = ",".join("?" for _ in vis) or "NULL"
        rows = []
        for a in o.agents.list():
            rec = o.agents.get_record(a.id)
            open_tasks = [t for t in o.tasks.for_component("insights").list_tasks(assignee=a.id)
                          if t.status not in (TaskStatus.COMPLETED, TaskStatus.CANCELLED) and t.project_id in vis]
            current = next((t for t in open_tasks if t.status == TaskStatus.IN_PROGRESS), None)
            scope = f"FROM executions e JOIN tasks t ON t.id=e.task_id WHERE e.agent_id=? AND t.project_id IN ({marks})"
            last = o.conn.execute(f"SELECT e.id AS id,e.status AS status,e.provider AS provider,e.created_at AS created_at "
                                  f"{scope} ORDER BY e.id DESC LIMIT 1", (a.id, *vis)).fetchone()
            ex_count = o.conn.execute(f"SELECT COUNT(*) {scope}", (a.id, *vis)).fetchone()[0]
            rows.append({"id": a.id, "name": a.name, "role": a.role, "department": a.department,
                         "state": rec.lifecycle_state.value, "definition_status": a.status.value,
                         "current_task": f"#{current.id} {current.title}" if current else "",
                         "open_tasks": len(open_tasks),
                         "last_execution": f"#{last['id']} {last['status']} via {last['provider']} at {last['created_at']}"
                                           if last else "never executed",
                         "executions": ex_count,
                         "capabilities": list(a.capabilities),
                         "runs_real_ai": False})
        return rows

    def provider_status(self) -> list[dict[str, Any]]:
        return self.o.providers.list()

    # ----------------------------------------------------------------- finance
    def finance(self, project_id: int) -> dict[str, Any]:
        """Planned (proposed) / approved / committed (reserved) / actual kept apart."""
        r = self.o.budget.report(project_id)
        pending = [a for a in self.o.approvals.pending()
                   if a.project_id == project_id and a.category.value in ("purchase", "paid_subscription", "budget_change")]
        return {"currency": r["currency"], "approved": r["approved"], "allocated": r["allocated_to_categories"],
                "planned": r["planned"], "committed": r["reserved"], "actual": r["actual"],
                "remaining": r["remaining"], "available": r["available"], "over_budget": r["over_budget"],
                "categories": r["categories"],
                "pending_expenditure_approvals": [{"id": a.id, "category": a.category.value, "subject": a.subject,
                                                   "max_amount": a.max_amount, "currency": a.currency} for a in pending]}

    # ------------------------------------------------------------- production
    def project_agents(self, project_id: int, principal) -> list[dict[str, Any]]:
        """Agents assigned to this project's open tasks (team view); empty unless the caller may view the project."""
        if project_id not in self.visible_project_ids(principal):
            return []
        counts: dict[str, int] = {}
        for t in self.o.tasks.for_component("insights").list_tasks(project_id=project_id):
            if t.assignee_agent_id and t.status not in (TaskStatus.COMPLETED, TaskStatus.CANCELLED):
                counts[t.assignee_agent_id] = counts.get(t.assignee_agent_id, 0) + 1
        return [{"agent": k, "open_tasks": v} for k, v in sorted(counts.items())]

    BOARD_COLUMNS = ("draft", "pending", "blocked", "ready", "assigned", "in_progress", "review", "revision_required",
                     "completed", "failed", "cancelled")

    @classmethod
    def board_from(cls, tasks) -> dict[str, list]:
        """Group tasks into board columns. The board is built from the SAME list the page's list view shows (already filtered by
        the caller's visibility and the page filters), so the two views and the metrics can never disagree."""
        board: dict[str, list] = {c: [] for c in cls.BOARD_COLUMNS}
        for t in tasks:
            board.setdefault(t.status.value, []).append(t)
        return board

    def task_board(self, principal, project_id: Optional[int] = None) -> dict[str, list]:
        """Visibility-filtered board for callers that have no page list of their own."""
        vis = self.visible_project_ids(principal)
        return self.board_from(t for t in self.o.tasks.for_component("insights").list_tasks(project_id=project_id)
                               if t.project_id in vis)
