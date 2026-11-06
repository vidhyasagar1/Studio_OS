"""Append-only audit log (immutability also enforced by DB triggers). Details are redacted."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from typing import Any, Optional

from ..core import correlation
from ..core.database import transaction, utcnow_iso
from ..core.exceptions import ConfigurationError
from ..core.identity import Actor, Permission, Principal, actor_name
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


def load_anchor_key(path) -> bytes:
    """The checkpoint-signing key lives in a file OUTSIDE the database (git-ignored under data/). It is created once, never logged and
    never stored in the database; anyone who can read both the database and this file can forge checkpoints."""
    import pathlib
    p = pathlib.Path(path)
    if p.is_file():
        data = p.read_bytes()
        if len(data) >= 32:
            return data[:32]
    p.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    p.write_bytes(key)
    return key


class AuditManager:
    CHECKPOINT_EVERY = 500      # an automatic checkpoint every N events

    def __init__(self, conn: sqlite3.Connection, identity=None, anchor_key: Optional[bytes] = None):
        self.conn = conn
        self.identity = identity   # set so Principal actors can be marked verified
        self.policy = None         # PolicyManager, injected by the orchestrator (checkpoint / export / verify decisions)
        self._anchor_key = anchor_key      # signs checkpoints; kept OUTSIDE the database (see `load_anchor_key`)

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
            self._maybe_checkpoint(cur.lastrowid)
        return self.get(cur.lastrowid)

    # ------------------------------------------------------------------ integrity (WP3)
    def _has_table(self, name: str) -> bool:
        return self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None

    def boundary(self) -> Optional[dict[str, Any]]:
        """The permanent historical boundary: rows up to `legacy_last_id` predate the hash chain and are unverifiable (not faked)."""
        if not self._has_table("audit_chain_boundary"):
            return None
        r = self.conn.execute("SELECT legacy_last_id, legacy_count, recorded_at, note FROM audit_chain_boundary WHERE id=1").fetchone()
        return dict(r) if r else None

    def _mac(self, fields: tuple) -> str:
        if not self._anchor_key:
            return ""
        return hmac.new(self._anchor_key, _SEP.join(str(f) for f in fields).encode("utf-8"), hashlib.sha256).hexdigest()

    def _insert_checkpoint(self, kind: str) -> Optional[dict[str, Any]]:
        head = self.conn.execute("SELECT id, row_hash FROM audit_log WHERE row_hash<>'' ORDER BY id DESC LIMIT 1").fetchone()
        if head is None:
            return None
        count = self.conn.execute("SELECT COUNT(*) FROM audit_log WHERE row_hash<>''").fetchone()[0]
        now = utcnow_iso()
        mac = self._mac((head["id"], head["row_hash"], count, now, kind))
        self.conn.execute("INSERT INTO audit_checkpoints (last_event_id, chain_hash, hashed_count, created_at, kind, hmac) "
                          "VALUES (?,?,?,?,?,?)", (head["id"], head["row_hash"], count, now, kind, mac))
        return {"last_event_id": head["id"], "chain_hash": head["row_hash"], "hashed_count": count, "created_at": now,
                "kind": kind, "hmac": mac, "signed": bool(mac)}

    def _maybe_checkpoint(self, new_id: int) -> None:
        if not self._has_table("audit_checkpoints"):
            return
        last = self.conn.execute("SELECT IFNULL(MAX(last_event_id), 0) FROM audit_checkpoints").fetchone()[0]
        if new_id - last >= self.CHECKPOINT_EVERY:
            self._insert_checkpoint("auto")

    def _authorize(self, key: str, actor) -> None:
        if self.policy is not None:
            self.policy.authorize_studio(key, actor)
        elif self.identity is not None:
            self.identity.require_human(actor, Permission.MANAGE_OPERATORS)
        else:
            raise ConfigurationError("audit administration needs a policy engine or an identity service")

    def create_checkpoint(self, actor, kind: str = "manual") -> dict[str, Any]:
        """Record the current head (event id, chain hash, count, time, HMAC). Verified human with manage_operators, or the
        `audit` / `backup` system components."""
        self._authorize("audit.checkpoint", actor)
        if kind not in ("manual", "backup", "export"):
            raise ConfigurationError("kind must be manual, backup or export")
        with transaction(self.conn):
            cp = self._insert_checkpoint(kind)
        if cp is None:
            raise ConfigurationError("there are no hashed audit rows to checkpoint")
        self.log(actor, "audit.checkpoint_created", "audit", str(cp["last_event_id"]), category="security",
                 details={"kind": kind, "last_event_id": cp["last_event_id"], "signed": cp["signed"]})
        return cp

    def export_anchor(self, actor) -> dict[str, Any]:
        """Create a fresh checkpoint and return it as an anchor to keep OUTSIDE the database (another machine, a USB stick, a
        ticket). Verifying the database against an old anchor later detects truncation, deletion and edits of everything up to it."""
        self._authorize("audit.export", actor)
        with transaction(self.conn):
            cp = self._insert_checkpoint("export")
        if cp is None:
            raise ConfigurationError("there are no hashed audit rows to anchor")
        self.log(actor, "audit.anchor_exported", "audit", str(cp["last_event_id"]), category="security",
                 details={"last_event_id": cp["last_event_id"], "signed": cp["signed"]})
        return {"format": "studioos-audit-anchor/1", **cp}

    def verify_against_anchor(self, anchor: Any) -> dict[str, Any]:
        """Compare the database with an anchor exported earlier (dict or JSON text). Read-only."""
        if isinstance(anchor, str):
            try:
                anchor = json.loads(anchor)
            except ValueError:
                return {"ok": False, "reason": "the anchor is not valid JSON"}
        need = ("last_event_id", "chain_hash", "hashed_count", "created_at", "kind")
        if not isinstance(anchor, dict) or any(k not in anchor for k in need):
            return {"ok": False, "reason": "the anchor is incomplete"}
        if anchor.get("hmac") and self._anchor_key:
            expect = self._mac((anchor["last_event_id"], anchor["chain_hash"], anchor["hashed_count"], anchor["created_at"], anchor["kind"]))
            if not hmac.compare_digest(expect, str(anchor["hmac"])):
                return {"ok": False, "reason": "the anchor signature is invalid (altered anchor or a different key)"}
        row = self.conn.execute("SELECT row_hash FROM audit_log WHERE id=?", (anchor["last_event_id"],)).fetchone()
        if row is None:
            return {"ok": False, "truncated": True,
                    "reason": f"event {anchor['last_event_id']} named by the anchor no longer exists: the log was truncated or the event deleted"}
        if row["row_hash"] != anchor["chain_hash"]:
            return {"ok": False, "reason": "the chain hash at the anchored event differs: events up to it were altered"}
        count = self.conn.execute("SELECT COUNT(*) FROM audit_log WHERE row_hash<>'' AND id<=?", (anchor["last_event_id"],)).fetchone()[0]
        if count != anchor["hashed_count"]:
            return {"ok": False, "reason": f"hashed row count up to the anchor is {count}, the anchor recorded {anchor['hashed_count']}"}
        return {"ok": True, "reason": "", "signature": "verified" if anchor.get("hmac") and self._anchor_key else
                ("anchor is unsigned" if not anchor.get("hmac") else "not checked (no key available)")}

    def verify_integrity(self) -> dict[str, Any]:
        """Full verification: chain continuity and content hashes, id contiguity (a missing event is a gap), the historical
        boundary (unhashed rows only before it), and every checkpoint (event exists, hash matches, signature, ordering). A
        checkpoint that names an event beyond the end of the log proves tail truncation. Events written after the newest
        checkpoint can still be truncated undetected: take checkpoints regularly and keep exported anchors elsewhere."""
        rows = self.conn.execute(
            "SELECT id,uid,at,actor,actor_type,actor_verified,category,action,entity_type,entity_id,details,project_id,result,"
            "correlation_id,prev_hash,row_hash FROM audit_log ORDER BY id").fetchall()
        boundary = self.boundary()
        legacy_last = boundary["legacy_last_id"] if boundary else None
        breaks: list[dict[str, Any]] = []
        legacy = verified = 0
        prev_hash, prev_id, anchored = "", legacy_last, False
        hashes: dict[int, str] = {}
        for r in rows:
            if not r["row_hash"]:
                if legacy_last is not None:
                    if r["id"] <= legacy_last:
                        legacy += 1
                    else:
                        breaks.append({"id": r["id"], "reason": "unhashed row after the legacy boundary"})
                elif anchored:
                    breaks.append({"id": r["id"], "reason": "unhashed row after the chain anchor"})
                else:
                    legacy += 1
                continue
            anchored = True
            fields = (r["uid"], r["at"], r["actor"], r["actor_type"], r["actor_verified"], r["category"], r["action"],
                      r["entity_type"], r["entity_id"], r["details"], "" if r["project_id"] is None else r["project_id"],
                      r["result"], r["correlation_id"])
            if prev_id is not None and r["id"] != prev_id + 1:
                breaks.append({"id": r["id"], "reason": f"sequence gap: event ids {prev_id + 1}..{r['id'] - 1} are missing"})
            if r["prev_hash"] != prev_hash:
                breaks.append({"id": r["id"], "reason": "chain gap: previous hash does not match"})
            elif chain_hash(r["prev_hash"], fields) != r["row_hash"]:
                breaks.append({"id": r["id"], "reason": "row content does not match its hash"})
            hashes[r["id"]] = r["row_hash"]
            prev_hash, prev_id = r["row_hash"], r["id"]
            verified += 1
        max_id = rows[-1]["id"] if rows else 0
        cp_info: dict[str, Any] = {"count": 0, "latest": None, "signed": 0, "unsigned": 0, "unverifiable": 0, "invalid": []}
        truncated = False
        if self._has_table("audit_checkpoints"):
            last_ev, last_cnt = -1, -1
            for cp in self.conn.execute("SELECT * FROM audit_checkpoints ORDER BY id"):
                cp_info["count"] += 1
                why = None
                if cp["last_event_id"] < last_ev or cp["hashed_count"] < last_cnt:
                    why = "checkpoint order goes backwards"
                actual = hashes.get(cp["last_event_id"])
                if actual is None:
                    why = why or f"event {cp['last_event_id']} is missing: the log was truncated or the event deleted"
                    truncated = truncated or cp["last_event_id"] > max_id
                elif actual != cp["chain_hash"]:
                    why = why or "chain hash differs from the event it names"
                if cp["hmac"]:
                    if self._anchor_key:
                        good = hmac.compare_digest(self._mac((cp["last_event_id"], cp["chain_hash"], cp["hashed_count"],
                                                              cp["created_at"], cp["kind"])), cp["hmac"])
                        cp_info["signed"] += 1 if good else 0
                        why = why or (None if good else "checkpoint signature is invalid")
                    else:
                        cp_info["unverifiable"] += 1
                else:
                    cp_info["unsigned"] += 1
                if why:
                    cp_info["invalid"].append({"checkpoint": cp["id"], "last_event_id": cp["last_event_id"], "reason": why})
                last_ev, last_cnt = cp["last_event_id"], cp["hashed_count"]
                cp_info["latest"] = {"id": cp["id"], "last_event_id": cp["last_event_id"], "created_at": cp["created_at"], "kind": cp["kind"]}
        for bad in cp_info["invalid"]:
            breaks.append({"id": bad["last_event_id"], "reason": f"checkpoint {bad['checkpoint']}: {bad['reason']}"})
        first = breaks[0] if breaks else None
        return {"ok": not breaks, "rows": len(rows), "hashed": verified, "legacy_unchained": legacy,
                "first_break": first["id"] if first else None, "reason": first["reason"] if first else "",
                "breaks": breaks[:20], "break_count": len(breaks), "boundary": boundary, "checkpoints": cp_info,
                "truncation_detected": truncated, "head": prev_hash,
                "limits": "events after the newest checkpoint can be truncated undetected; pre-boundary rows are unverifiable"}

    def verify_chain(self, limit: Optional[int] = None) -> dict[str, Any]:
        """Backwards-compatible name for `verify_integrity()`."""
        return self.verify_integrity()

    def verify_integrity_as(self, actor) -> dict[str, Any]:
        self._authorize("audit.verify", actor)
        return self.verify_integrity()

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
