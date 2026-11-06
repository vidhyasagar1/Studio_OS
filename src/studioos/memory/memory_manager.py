"""Memory: studio, project and agent knowledge in SQLite with versions, provenance and isolation.

Trust is DERIVED from the verified principal that performs the write; no caller can assert it:

  principal type   writes allowed                               stored trust
  HUMAN            studio (needs write_studio_memory),          human
                   project / agent (needs operate)
  AGENT            project memory, and ONLY its own agent       ai_unverified
                   memory (needs the write_memory capability)
  SYSTEM           project / agent memory                       system

* Agents can never write studio memory and can never produce `human` trust.
* An agent editing a human entry downgrades it to ai_unverified (logged as a provenance change).
* ai_unverified -> human happens only through verify() by a verified human with verify_memory.
* Updates need the version you read (optimistic concurrency); history rows are append-only (DB triggers).
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Optional

from ..core.database import like_pattern, transaction, utcnow_iso
from ..core.exceptions import (ConfigurationError, ConflictError, NotFoundError, PermissionDenied,
                               ValidationFailed)
from ..core.identity import Permission, Principal, PrincipalType
from ..core.models import MemoryEntry, MemoryScope, MemoryVersion
from ..core.permissions import AgentPermission

CATEGORIES: dict[MemoryScope, set[str]] = {
    MemoryScope.STUDIO: {"principle", "policy", "standard", "decision"},
    MemoryScope.PROJECT: {"game_design", "character", "quest", "worldbuilding",
                          "technical_decision", "production_record"},
    MemoryScope.AGENT: {"task_summary", "execution_summary", "lesson", "known_limitation"},
}
MAX_CONTENT = 200_000
MAX_IMPORT_BYTES = 200_000


def _entry(r: sqlite3.Row) -> MemoryEntry:
    d = dict(r)
    d["tags"] = json.loads(d["tags"])
    d["provenance"] = json.loads(d["provenance"])
    return MemoryEntry(**d)


class MemoryManager:
    def __init__(self, conn: sqlite3.Connection, audit=None, agents=None, identity=None, fs=None):
        self.conn, self.audit, self.agents, self.identity, self.fs = conn, audit, agents, identity, fs

    # ------------------------------------------------------------- authority
    def _authorize(self, principal: object, scope: MemoryScope, agent_id: Optional[str]) -> tuple[Principal, str]:
        """Return (verified principal, trust level) or raise. Name strings are never accepted."""
        if self.identity is None:
            raise ConfigurationError("MemoryManager has no IdentityService; memory writes are disabled")
        p = self.identity.verify(principal)                       # forged/expired/stale -> AuthenticationError
        if p.type is PrincipalType.HUMAN:
            needed = Permission.WRITE_STUDIO_MEMORY if scope == MemoryScope.STUDIO else Permission.OPERATE
            self.identity.require_human(p, needed)
            return p, "human"
        if scope == MemoryScope.STUDIO:
            raise PermissionDenied(f"{p.type.value} principals cannot write studio memory")
        if p.type is PrincipalType.AGENT:
            aid = p.id.split(":", 1)[1]
            if self.agents is None:
                raise ConfigurationError("MemoryManager has no agent registry")
            self.agents.require_permission(aid, AgentPermission.WRITE_MEMORY)   # inactive / lacks capability
            if scope == MemoryScope.AGENT and aid != agent_id:
                raise PermissionDenied("an agent can only write its own memory")
            return p, "ai_unverified"
        return p, "system"

    def _validate_target(self, scope: MemoryScope, category: str, project_id, agent_id) -> None:
        if category not in CATEGORIES[scope]:
            raise ValidationFailed(f"category '{category}' is not valid for {scope.value} memory "
                                   f"(allowed: {sorted(CATEGORIES[scope])})")
        if scope == MemoryScope.STUDIO and (project_id is not None or agent_id is not None):
            raise ValidationFailed("studio memory has no project or agent")
        if scope == MemoryScope.PROJECT:
            if project_id is None or agent_id is not None:
                raise ValidationFailed("project memory needs a project_id and no agent_id")
            if self.conn.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone() is None:
                raise NotFoundError(f"project {project_id} not found")
        if scope == MemoryScope.AGENT:
            if not agent_id:
                raise ValidationFailed("agent memory needs an agent_id")
            if self.conn.execute("SELECT 1 FROM agents WHERE id=?", (agent_id,)).fetchone() is None:
                raise NotFoundError(f"agent '{agent_id}' not found")

    @staticmethod
    def _provenance(p: Principal, source_ref: str, **extra) -> dict[str, Any]:
        return {"principal": p.id, "principal_type": p.type.value, "verified": True,
                "source_ref": source_ref, "at": utcnow_iso(), **extra}

    # ---------------------------------------------------------------- writing
    def create(self, scope: MemoryScope, category: str, key: str, content: str, *, principal: Principal,
               source_ref: str = "", title: str = "", tags: Optional[list[str]] = None,
               project_id: Optional[int] = None, agent_id: Optional[str] = None) -> MemoryEntry:
        scope = MemoryScope(scope)
        if not key or not key.strip():
            raise ValidationFailed("memory key required")
        if len(content) > MAX_CONTENT:
            raise ValidationFailed("content too large")
        self._validate_target(scope, category, project_id, agent_id)
        p, trust = self._authorize(principal, scope, agent_id)
        prov = self._provenance(p, source_ref)
        now = utcnow_iso()
        with transaction(self.conn):
            try:
                cur = self.conn.execute(
                    """INSERT INTO memory_entries (scope,project_id,agent_id,category,key,title,content,tags,
                       version,trust,provenance,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,1,?,?,?,?)""",
                    (scope.value, project_id, agent_id, category, key.strip(), title, content,
                     json.dumps(tags or []), trust, json.dumps(prov), now, now))
            except sqlite3.IntegrityError:
                raise ConflictError(f"memory entry '{category}/{key}' already exists; use update()") from None
            self._record_version(cur.lastrowid, 1, title, content, p.id, "created", prov)
            self._audit(p, "memory.created", cur.lastrowid, scope=scope.value, category=category, key=key,
                        trust=trust)
        return self.get(cur.lastrowid)

    def update(self, entry_id: int, content: str, *, principal: Principal, expected_version: int,
               source_ref: str = "", title: Optional[str] = None, tags: Optional[list[str]] = None,
               note: str = "") -> MemoryEntry:
        cur = self.get(entry_id)
        if len(content) > MAX_CONTENT:
            raise ValidationFailed("content too large")
        p, trust = self._authorize(principal, cur.scope, cur.agent_id)
        if expected_version != cur.version:
            raise ConflictError(f"entry {entry_id} is at version {cur.version}, "
                                f"you edited version {expected_version}; re-read and merge")
        prov = self._provenance(p, source_ref)
        new_title = cur.title if title is None else title
        with transaction(self.conn):
            res = self.conn.execute(
                """UPDATE memory_entries SET title=?, content=?, tags=?, version=version+1, trust=?,
                   provenance=?, updated_at=? WHERE id=? AND version=?""",
                (new_title, content, json.dumps(cur.tags if tags is None else tags), trust,
                 json.dumps(prov), utcnow_iso(), entry_id, expected_version))
            if res.rowcount != 1:
                raise ConflictError(f"entry {entry_id} changed concurrently")
            self._record_version(entry_id, cur.version + 1, new_title, content, p.id, note or "updated", prov)
            self._audit(p, "memory.updated", entry_id, version=cur.version + 1)
            if trust != cur.trust or cur.provenance.get("principal") != p.id:
                self._audit(p, "memory.provenance_changed", entry_id, from_trust=cur.trust, to_trust=trust,
                            from_principal=cur.provenance.get("principal"), to_principal=p.id)
        return self.get(entry_id)

    def verify(self, entry_id: int, principal: Principal, note: str = "") -> MemoryEntry:
        """ai_unverified -> human. Only a verified human with verify_memory can elevate trust."""
        if self.identity is None:
            raise ConfigurationError("MemoryManager has no IdentityService")
        who = self.identity.require_human(principal, Permission.VERIFY_MEMORY)
        cur = self.get(entry_id)
        if cur.trust != "ai_unverified":
            raise ValidationFailed(f"entry {entry_id} is '{cur.trust}'; only ai_unverified entries need verification")
        prov = {**cur.provenance, "verified_by": who.id, "verified_at": utcnow_iso()}
        with transaction(self.conn):
            self.conn.execute("UPDATE memory_entries SET trust='human', provenance=? WHERE id=?",
                              (json.dumps(prov), entry_id))
            self._audit(who, "memory.verified", entry_id, note=note)
            self._audit(who, "memory.provenance_changed", entry_id, from_trust="ai_unverified",
                        to_trust="human", from_principal=cur.provenance.get("principal"), to_principal=who.id)
        return self.get(entry_id)

    def import_markdown_file(self, path: str | Path, scope: MemoryScope, category: str, key: str,
                             principal: Principal, project_id: Optional[int] = None) -> MemoryEntry:
        """Create-or-update an entry from a Markdown file inside the allowed import folders."""
        if self.fs is None:
            raise ConfigurationError("MemoryManager has no FileAccessPolicy; imports are disabled")
        safe = self.fs.resolve("import", path, must_be="file", suffixes={".md"}, max_bytes=MAX_IMPORT_BYTES)
        text = safe.read_text(encoding="utf-8")
        existing = self.find(scope, category, key, project_id=project_id)
        if existing:
            return self.update(existing.id, text, principal=principal, expected_version=existing.version,
                               source_ref=safe.name, note="re-imported")
        return self.create(scope, category, key, text, principal=principal, source_ref=safe.name,
                           title=key, project_id=project_id)

    # ---------------------------------------------------------------- reading
    def get(self, entry_id: int, *, project_id: Optional[int] = None) -> MemoryEntry:
        """With project_id, entries of any other project are invisible (isolation for ID lookups)."""
        r = self.conn.execute("SELECT * FROM memory_entries WHERE id=?", (entry_id,)).fetchone()
        if r is None or (project_id is not None and r["project_id"] != project_id):
            raise NotFoundError(f"memory entry {entry_id} not found")
        return _entry(r)

    def find(self, scope: MemoryScope, category: str, key: str, project_id: Optional[int] = None,
             agent_id: Optional[str] = None) -> Optional[MemoryEntry]:
        r = self.conn.execute(
            """SELECT * FROM memory_entries WHERE scope=? AND category=? AND key=?
               AND IFNULL(project_id,0)=? AND IFNULL(agent_id,'')=?""",
            (MemoryScope(scope).value, category, key, project_id or 0, agent_id or "")).fetchone()
        return _entry(r) if r else None

    def list(self, scope: Optional[MemoryScope] = None, category: Optional[str] = None,
             project_id: Optional[int] = None, agent_id: Optional[str] = None) -> list[MemoryEntry]:
        clauses, args = [], []
        if scope:
            clauses.append("scope=?")
            args.append(MemoryScope(scope).value)
        if category:
            clauses.append("category=?")
            args.append(category)
        if project_id is not None:
            clauses.append("project_id=?")
            args.append(project_id)
        if agent_id is not None:
            clauses.append("agent_id=?")
            args.append(agent_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return [_entry(r) for r in self.conn.execute(f"SELECT * FROM memory_entries{where} ORDER BY id", args)]

    def search(self, text: str, project_id: Optional[int] = None, agent_id: Optional[str] = None,
               include_studio: bool = True, unverified_only: bool = False) -> list[MemoryEntry]:
        like = like_pattern(text)
        visible, vargs = [], []
        if include_studio:
            visible.append("scope='studio'")
        if project_id is not None:
            visible.append("(scope='project' AND project_id=?)")
            vargs.append(project_id)
        if agent_id is not None:
            visible.append("(scope='agent' AND agent_id=?)")
            vargs.append(agent_id)
        if not visible:
            return []
        q = ("SELECT * FROM memory_entries WHERE (key LIKE ? ESCAPE '!' OR title LIKE ? ESCAPE '!' "
             "OR content LIKE ? ESCAPE '!' OR tags LIKE ? ESCAPE '!') AND (" + " OR ".join(visible) + ")")
        if unverified_only:
            q += " AND trust='ai_unverified'"
        return [_entry(r) for r in self.conn.execute(q + " ORDER BY id", [like] * 4 + vargs)]

    def history(self, entry_id: int) -> list[MemoryVersion]:
        self.get(entry_id)
        out = []
        for r in self.conn.execute("SELECT * FROM memory_versions WHERE entry_id=? ORDER BY version", (entry_id,)):
            d = dict(r)
            d["provenance"] = json.loads(d["provenance"])
            out.append(MemoryVersion(**d))
        return out

    def get_version(self, entry_id: int, version: int) -> MemoryVersion:
        for v in self.history(entry_id):
            if v.version == version:
                return v
        raise NotFoundError(f"entry {entry_id} has no version {version}")

    def find_conflicts(self, scope: MemoryScope = MemoryScope.PROJECT,
                       project_id: Optional[int] = None) -> list[list[MemoryEntry]]:
        groups: dict[str, list[MemoryEntry]] = {}
        for e in self.list(scope=scope, project_id=project_id):
            if e.title.strip():
                groups.setdefault(e.title.strip().lower(), []).append(e)
        return [g for g in groups.values() if len(g) > 1 and len({x.content for x in g}) > 1]

    # ---------------------------------------------------------------- helpers
    def _record_version(self, entry_id, version, title, content, author, note, prov) -> None:
        self.conn.execute(
            """INSERT INTO memory_versions (entry_id,version,title,content,updated_by,note,provenance,at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (entry_id, version, title, content, author, note, json.dumps(prov), utcnow_iso()))

    def _audit(self, actor, action, entry_id, **details) -> None:
        if self.audit:
            self.audit.log(actor, action, "memory", str(entry_id), category="memory", details=details)
