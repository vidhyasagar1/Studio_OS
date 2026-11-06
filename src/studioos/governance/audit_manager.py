"""Append-only audit log (immutability also enforced by DB triggers). Details are redacted."""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Optional

from ..core.database import transaction, utcnow_iso
from ..core.identity import Actor, Principal, actor_name
from ..core.logging_config import redact, redact_obj
from ..core.models import AuditEntry


def actor_type_of(actor: str) -> str:
    a = actor.strip().lower()
    if a.startswith("agent"):
        return "agent"
    if a.startswith("system"):
        return "system"
    return "user"


class AuditManager:
    def __init__(self, conn: sqlite3.Connection, identity=None):
        self.conn = conn
        self.identity = identity   # set so Principal actors can be marked verified

    def log(self, actor: Actor, action: str, entity_type: str = "", entity_id: str = "",
            category: str = "system", details: Optional[dict[str, Any]] = None,
            project_id: Optional[int] = None, result: str = "success") -> AuditEntry:
        if result not in ("success", "denied", "failure"):
            raise ValueError("audit result must be success, denied or failure")
        payload = json.dumps(redact_obj(details or {}), default=str)
        name, verified = actor_name(actor), False
        atype = actor_type_of(name)
        if isinstance(actor, Principal):
            atype = {"human": "user", "agent": "agent", "system": "system"}[actor.type.value]
            verified = bool(self.identity and self.identity.is_valid(actor))
        with transaction(self.conn):
            cur = self.conn.execute(
                """INSERT INTO audit_log (at,actor,actor_type,actor_verified,category,action,entity_type,entity_id,
                   details,project_id,result) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (utcnow_iso(), redact(name), atype, int(verified), category, action,
                 entity_type, str(entity_id), payload, project_id, result))
        return self.get(cur.lastrowid)

    def get(self, entry_id: int) -> AuditEntry:
        d = dict(self.conn.execute("SELECT * FROM audit_log WHERE id=?", (entry_id,)).fetchone())
        d["details"] = json.loads(d["details"])
        d["actor_verified"] = bool(d["actor_verified"])
        return AuditEntry(**d)

    def query(self, category: Optional[str] = None, actor: Optional[str] = None,
              actor_type: Optional[str] = None, entity_type: Optional[str] = None,
              entity_id: Optional[str] = None, action_prefix: Optional[str] = None,
              since: Optional[str] = None, limit: int = 200, project_id: Optional[int] = None,
              result: Optional[str] = None) -> list[AuditEntry]:
        clauses, args = [], []
        for col, val in (("category", category), ("actor", actor), ("actor_type", actor_type),
                         ("entity_type", entity_type), ("entity_id", None if entity_id is None else str(entity_id)),
                         ("project_id", project_id), ("result", result)):
            if val is not None:
                clauses.append(f"{col}=?")
                args.append(val)
        if action_prefix:
            clauses.append("action LIKE ? ESCAPE '!'")
            args.append(action_prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%")
        if since:
            clauses.append("at >= ?")
            args.append(since)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.conn.execute(
            f"SELECT id FROM audit_log{where} ORDER BY id DESC LIMIT ?", [*args, max(1, min(limit, 5000))])
        return [self.get(r[0]) for r in rows]

    def recent(self, limit: int = 50) -> list[AuditEntry]:
        return self.query(limit=limit)

    def count(self, category: Optional[str] = None) -> int:
        if category:
            return self.conn.execute("SELECT COUNT(*) FROM audit_log WHERE category=?", (category,)).fetchone()[0]
        return self.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
