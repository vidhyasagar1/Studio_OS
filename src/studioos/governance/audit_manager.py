"""Append-only audit log (immutability also enforced by DB triggers). Details are redacted."""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from typing import Any, Optional

from ..core import correlation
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


_SEP = "\x1f"


def chain_hash(prev_hash: str, fields: tuple) -> str:
    """Hash of one audit row bound to its predecessor (tamper evidence: editing, deleting or inserting a row breaks the chain)."""
    return hashlib.sha256(_SEP.join([prev_hash, *[str(f) for f in fields]]).encode("utf-8")).hexdigest()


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
        uid, at, corr = secrets.token_hex(16), utcnow_iso(), correlation.current()
        with transaction(self.conn):                     # BEGIN IMMEDIATE: reading the head and appending is atomic
            prev = (self.conn.execute("SELECT row_hash FROM audit_log WHERE row_hash<>'' ORDER BY id DESC LIMIT 1")
                    .fetchone() or [""])[0]
            fields = (uid, at, redact(name), atype, int(verified), category, action, entity_type, str(entity_id), payload,
                      "" if project_id is None else project_id, result, corr)
            cur = self.conn.execute(
                """INSERT INTO audit_log (uid,at,actor,actor_type,actor_verified,category,action,entity_type,entity_id,
                   details,project_id,result,correlation_id,prev_hash,row_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (uid, at, redact(name), atype, int(verified), category, action, entity_type, str(entity_id), payload,
                 project_id, result, corr, prev, chain_hash(prev, fields)))
        return self.get(cur.lastrowid)

    def verify_chain(self, limit: Optional[int] = None) -> dict[str, Any]:
        """Recompute the hash chain. Rows written before migration 013 carry no hash (`legacy_unchained`); the chain is anchored at
        the first hashed row. A hashed row that was edited, a gap or a reordering, or an unhashed row appended after the anchor is
        reported as `first_break`. Truncation of the newest rows is not detectable from inside the database: keep `head` somewhere
        else (backups, health reports)."""
        rows = self.conn.execute(
            "SELECT id,uid,at,actor,actor_type,actor_verified,category,action,entity_type,entity_id,details,project_id,result,"
            "correlation_id,prev_hash,row_hash FROM audit_log ORDER BY id").fetchall()
        legacy = verified = 0
        prev, anchored, first_break, reason = "", False, None, ""
        for r in rows:
            if not r["row_hash"]:
                if anchored and first_break is None:
                    first_break, reason = r["id"], "unhashed row after the chain anchor"
                legacy += 0 if anchored else 1
                continue
            if not anchored:
                anchored = True
            expect_prev = prev
            fields = (r["uid"], r["at"], r["actor"], r["actor_type"], r["actor_verified"], r["category"], r["action"],
                      r["entity_type"], r["entity_id"], r["details"], "" if r["project_id"] is None else r["project_id"],
                      r["result"], r["correlation_id"])
            if r["prev_hash"] != expect_prev:
                first_break, reason = (r["id"], "chain gap: previous hash does not match") if first_break is None else (first_break, reason)
            elif chain_hash(r["prev_hash"], fields) != r["row_hash"]:
                first_break, reason = (r["id"], "row content does not match its hash") if first_break is None else (first_break, reason)
            prev = r["row_hash"]
            verified += 1
        return {"ok": first_break is None, "rows": len(rows), "hashed": verified, "legacy_unchained": legacy,
                "first_break": first_break, "reason": reason, "head": prev}

    @staticmethod
    def _entry(row) -> AuditEntry:
        d = dict(row)
        d["details"] = json.loads(d["details"])
        d["actor_verified"] = bool(d["actor_verified"])
        return AuditEntry(**d)

    def get(self, entry_id: int) -> AuditEntry:
        return self._entry(self.conn.execute("SELECT * FROM audit_log WHERE id=?", (entry_id,)).fetchone())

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
        rows = self.conn.execute(                       # ONE query (it used to fetch ids and then each row separately)
            f"SELECT * FROM audit_log{where} ORDER BY id DESC LIMIT ?", [*args, max(1, min(limit, 5000))])
        return [self._entry(r) for r in rows]

    def recent(self, limit: int = 50) -> list[AuditEntry]:
        return self.query(limit=limit)

    def count(self, category: Optional[str] = None) -> int:
        if category:
            return self.conn.execute("SELECT COUNT(*) FROM audit_log WHERE category=?", (category,)).fetchone()[0]
        return self.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
