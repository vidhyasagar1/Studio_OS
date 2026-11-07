"""Read models for the Security, Governance and System Health dashboards.

Authorization is enforced HERE, not in the pages: studio-wide security data needs `manage_operators`; project data is limited to the
projects the caller may view; system health needs a verified human. Nothing returned contains credential material (no hashes, salts,
passphrases, full session ids, API keys or full file paths of secrets).
"""
from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any, Optional

from ..core.database import utcnow
from ..core.exceptions import PermissionDenied
from ..core.health import run_health_checks
from ..core.identity import Permission, PrincipalType
from ..core.migrations import applied_versions, current_version, latest_version


class SecurityInsights:
    def __init__(self, orchestrator):
        self.o = orchestrator

    # ------------------------------------------------------------- authorization
    def _admin(self, principal):
        return self.o.identity.require_human(principal, Permission.MANAGE_OPERATORS)

    def _human(self, principal):
        p = self.o.identity.verify(principal)
        if p.type is not PrincipalType.HUMAN:
            raise PermissionDenied("only a verified human may view this")
        return p

    def _visible_projects(self, p) -> list:
        projects = self.o.tasks.list_projects()
        ids = set(self.o.access.visible_project_ids(p, [x.id for x in projects]))
        return [x for x in projects if x.id in ids]

    @staticmethod
    def _event(e) -> dict[str, Any]:
        return {"id": e.id, "at": e.at, "actor": e.actor, "action": e.action, "result": e.result,
                "project_id": e.project_id, "resource": f"{e.entity_type}:{e.entity_id}" if e.entity_type else "",
                "reason": str(e.details.get("reason", ""))[:200], "correlation_id": e.correlation_id}

    # ------------------------------------------------------------- security
    def security_events(self, principal, limit: int = 100, only_denied: bool = False) -> list[dict]:
        self._admin(principal)
        return [self._event(e) for e in self.o.audit.query(category="security", limit=limit,
                                                           result="denied" if only_denied else None)]

    def permission_denials(self, principal, limit: int = 100) -> list[dict]:
        self._admin(principal)
        return [self._event(e) for e in self.o.audit.query(result="denied", limit=limit)]

    def login_failures(self, principal, hours: int = 24) -> dict[str, Any]:
        self._admin(principal)
        since = (utcnow() - timedelta(hours=max(1, hours))).isoformat(timespec="seconds")
        failed = self.o.audit.query(action_prefix="auth.failed", since=since, limit=1000)
        locked = self.o.audit.query(action_prefix="auth.locked_out", since=since, limit=1000)
        by: dict[str, int] = {}
        for e in failed:
            by[e.entity_id or e.actor] = by.get(e.entity_id or e.actor, 0) + 1
        return {"hours": hours, "failed": len(failed), "locked_out": len(locked), "by_operator": by,
                "recent": [self._event(e) for e in (failed + locked)[:50]]}

    def operators(self, principal) -> list[dict]:
        self._admin(principal)
        now = self.o.identity._now()
        out = []
        for op in self.o.identity.list_operators():
            r = self.o.conn.execute("SELECT COUNT(*) FROM operator_sessions WHERE LOWER(operator)=LOWER(?) AND revoked_at IS NULL "
                                    "AND expires_at > ?", (op.name, now)).fetchone()[0]
            projects = self.o.conn.execute("SELECT COUNT(*) FROM project_members WHERE LOWER(operator)=LOWER(?)",
                                           (op.name,)).fetchone()[0]
            row = self.o.conn.execute("SELECT failed_attempts, locked_until FROM operators WHERE id=?", (op.id,)).fetchone()
            out.append({"name": op.name, "role": op.role, "active": op.active, "last_login": op.last_login,
                        "failed_attempts": row[0], "locked_until": row[1], "active_sessions": r, "projects": projects})
        return out

    def project_access(self, principal) -> list[dict]:
        """Access mode, role counts, owners and the caller's own role for every project the caller may view."""
        p = self._human(principal)
        out = []
        for proj in self._visible_projects(p):
            members = self.o.access.members(proj.id)
            roles: dict[str, int] = {}
            for m in members:
                roles[m.role] = roles.get(m.role, 0) + 1
            out.append({"project_id": proj.id, "name": proj.name, "access_mode": proj.access_mode,
                        "members": len(members), "roles": roles,
                        "owners": [m.operator for m in members if m.role == "owner"],
                        "my_role": self.o.access.role_of(proj.id, p.id),
                        "warning": "legacy open project: any operator with the global permission has access"
                        if proj.access_mode == "open" else ""})
        return out

    # ------------------------------------------------------------- governance
    def governance(self, principal) -> dict[str, Any]:
        p = self._human(principal)
        visible = {x.id for x in self._visible_projects(p)}
        admin = Permission.MANAGE_OPERATORS.value in self.o.identity.permissions_of(p)

        def mine(project_id: Optional[int]) -> bool:
            return project_id is None or project_id in visible

        pending = [a for a in self.o.approvals.pending() if mine(a.project_id)]
        decided = [a for a in self.o.approvals.list() if a.status.value != "pending" and mine(a.project_id)][-50:]
        policy = [self._event(e) for e in self.o.audit.query(action_prefix="policy.", limit=300)
                  if admin or (e.project_id is not None and e.project_id in visible)][:100]
        budget = []
        for proj in self._visible_projects(p):
            s = self.o.budget.summary(proj.id)
            budget.append({"project_id": proj.id, "name": proj.name, "approved": s.approved, "available": s.available,
                           "actual": s.actual, "committed": getattr(s, "committed", None),
                           "reservations": [{"id": r.id, "amount": r.amount, "category": getattr(r.category, "value", r.category), "status": r.status}
                                            for r in self.o.budget.reservations(proj.id)][-20:]})
        return {"pending": [{"id": a.id, "category": a.category.value, "subject": a.subject, "requested_by": a.requested_by,
                             "risk": a.risk.value, "project_id": a.project_id, "expires_at": a.expires_at} for a in pending],
                "history": [{"id": a.id, "category": a.category.value, "status": a.status.value, "decided_by": a.decided_by,
                             "requested_by": a.requested_by, "project_id": a.project_id} for a in decided],
                "policy_decisions": policy, "budget": budget}

    # ------------------------------------------------------------- system health
    def system_health(self, principal) -> dict[str, Any]:
        self._human(principal)
        o, now = self.o, utcnow()
        conn = o.conn
        checks = [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in run_health_checks(o.settings, conn)]

        def counts(sql: str) -> dict[str, int]:
            return {str(r[0]): r[1] for r in conn.execute(sql)}

        stale_cut = (now - timedelta(minutes=60)).isoformat(timespec="seconds")
        stale = conn.execute("SELECT COUNT(*) FROM executions WHERE status IN ('scheduled','awaiting_human') AND created_at < ?",
                             (stale_cut,)).fetchone()[0]
        agents_bad = [{"id": r["id"], "state": r["lifecycle_state"], "health": r["health"]} for r in conn.execute(
            "SELECT id, lifecycle_state, health FROM agents WHERE health IN ('degraded','error') OR lifecycle_state='error'")]
        s = o.settings
        return {
            "checks": checks,
            "schema": {"current": current_version(conn), "latest": latest_version(), "applied": applied_versions(conn)},
            "agents": {"by_state": counts("SELECT lifecycle_state, COUNT(*) FROM agents GROUP BY 1"),
                       "by_health": counts("SELECT health, COUNT(*) FROM agents GROUP BY 1"), "attention": agents_bad},
            "workflows": counts("SELECT status, COUNT(*) FROM workflow_runs GROUP BY 1"),
            "executions": {"by_status": counts("SELECT status, COUNT(*) FROM executions GROUP BY 1"),
                           "stale_unfinished": stale},
            "unity": {"execution_enabled": bool(s.unity_execution_enabled), "editor_configured": s.unity_editor_path is not None,
                      "editor_file": s.unity_editor_path.name if s.unity_editor_path else "",
                      "projects": counts("SELECT status, COUNT(*) FROM unity_projects GROUP BY 1"),
                      "runs": counts("SELECT status, COUNT(*) FROM unity_runs GROUP BY 1"),
                      "validation": ("A real Unity 2022.3.28f1 was driven through StudioOS on a MINIMAL probe project (2026-11-06; see "
                                     "docs/UNITY_INTEGRATION.md). Not validated on a real game project. StudioOS cannot tell a stand-in "
                                     "editor from the real one, so this page does not claim validation for your configuration."),
                      "note": "Unity execution is disabled unless explicitly configured; results here come from StudioOS records."},
            "backups": self._backups(Path(s.backup_dir)),
            "audit_chain": o.audit.verify_chain(),
        }

    @staticmethod
    def _backups(directory: Path) -> dict[str, Any]:
        files = sorted(directory.glob("studioos_*.db"), key=lambda p: p.stat().st_mtime) if directory.is_dir() else []
        if not files:
            return {"count": 0, "newest": None, "integrity": "no backups found"}
        newest = files[-1]
        try:
            c = sqlite3.connect(f"file:{newest.as_posix()}?mode=ro", uri=True)
            try:
                integrity = c.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                c.close()
        except sqlite3.Error as e:
            integrity = f"cannot open: {type(e).__name__}"
        age_h = (utcnow().timestamp() - newest.stat().st_mtime) / 3600
        return {"count": len(files), "newest": {"name": newest.name, "bytes": newest.stat().st_size,
                                                 "age_hours": round(age_h, 1)}, "integrity": integrity}
