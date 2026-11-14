"""Memory: studio, project and agent knowledge in SQLite with versions, provenance, verification and isolation.

Trust is DERIVED from the verified principal that performs the write; no caller can assert it:

  writer            writes allowed                                    starts as
  HUMAN             studio (needs write_studio_memory),               HUMAN_REVIEWED
                    project / agent (needs operate)
  AGENT             project memory, and ONLY its own agent memory     AGENT_GENERATED
  SYSTEM            project / agent memory                            UNVERIFIED

Verification ladder: UNVERIFIED / AGENT_GENERATED -> HUMAN_REVIEWED (an operator accepted it) -> HUMAN_VERIFIED
(an authorized human certified it as authoritative) -> SUPERSEDED (replaced by a newer entry; final).
* Agents can never write studio memory and can never produce a human status.
* HUMAN_VERIFIED entries are authoritative: agents cannot change them at all; a human needs verify_memory and the
  edit drops the entry back to HUMAN_REVIEWED so it must be re-verified. Raw SQL cannot rewrite them either.
* Conflicts are detected, persisted and reported; nothing is silently overwritten - a human resolves them.
* Updates need the version you read (optimistic concurrency); history rows are append-only (DB triggers).
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Optional

from ..core.infrastructure import InfrastructureView
from ..core.database import transaction, utcnow_iso
from ..core.exceptions import (AuthenticationError, ConfigurationError, ConflictError, NotFoundError, PermissionDenied,
                               ProviderDisabled, ValidationFailed)
from ..core.identity import Permission, Principal, PrincipalType
from ..core.models import (MemoryConflict, MemoryEntry, MemoryScope, MemoryVersion, VerificationStatus as VS)
from ..core.permissions import AgentPermission
from .embeddings import EmbeddingProvider, NullEmbeddingProvider

CATEGORIES: dict[MemoryScope, set[str]] = {
    MemoryScope.STUDIO: {"principle", "policy", "standard", "decision"},
    MemoryScope.PROJECT: {"game_design", "character", "quest", "worldbuilding",
                          "technical_decision", "production_record"},
    MemoryScope.AGENT: {"task_summary", "execution_summary", "lesson", "known_limitation"},
}
MAX_CONTENT = 200_000
MAX_IMPORT_BYTES = 200_000
_RANK = {VS.UNVERIFIED: 0, VS.AGENT_GENERATED: 1, VS.HUMAN_REVIEWED: 2, VS.HUMAN_VERIFIED: 3, VS.SUPERSEDED: -1}
_TRUST = {VS.UNVERIFIED: "system", VS.AGENT_GENERATED: "ai_unverified", VS.HUMAN_REVIEWED: "human",
          VS.HUMAN_VERIFIED: "human", VS.SUPERSEDED: "human"}


def _entry(r: sqlite3.Row) -> MemoryEntry:
    d = dict(r)
    for k in ("tags", "provenance", "related_tasks", "related_deliverables"):
        d[k] = json.loads(d.get(k) or ("{}" if k == "provenance" else "[]"))
    return MemoryEntry(**d)


def fts_query(text: str) -> Optional[str]:
    """Turn user text into a safe FTS5 query: every token quoted + prefix-matched; operators cannot be injected."""
    tokens = re.findall(r"[A-Za-z0-9_]+", text or "")[:12]
    return " ".join(f'"{t}"*' for t in tokens) if tokens else None


class MemoryManager:
    def __init__(self, conn: sqlite3.Connection, audit=None, agents=None, identity=None, fs=None, tasks=None,
                 semantic: Optional[EmbeddingProvider] = None):
        self.conn, self.audit, self.agents, self.identity, self.fs, self.tasks = conn, audit, agents, identity, fs, tasks
        self.semantic = semantic or NullEmbeddingProvider()

    # ------------------------------------------------------------- authority
    def _authorize(self, principal: object, scope: MemoryScope, agent_id: Optional[str]) -> tuple[Principal, VS]:
        """Return (verified principal, starting status) or raise. Name strings are never accepted."""
        if self.identity is None:
            raise ConfigurationError("MemoryManager has no IdentityService; memory writes are disabled")
        p = self.identity.verify(principal)
        if p.type is PrincipalType.HUMAN:
            needed = Permission.WRITE_STUDIO_MEMORY if scope == MemoryScope.STUDIO else Permission.OPERATE
            self.identity.require_human(p, needed)
            return p, VS.HUMAN_REVIEWED
        if scope == MemoryScope.STUDIO:
            raise PermissionDenied(f"{p.type.value} principals cannot write studio memory")
        if p.type is PrincipalType.AGENT:
            aid = p.id.split(":", 1)[1]
            if self.agents is None:
                raise ConfigurationError("MemoryManager has no agent registry")
            self.agents.require_permission(aid, AgentPermission.WRITE_MEMORY)
            if scope == MemoryScope.AGENT and aid != agent_id:
                raise PermissionDenied("an agent can only write its own memory")
            return p, VS.AGENT_GENERATED
        return p, VS.UNVERIFIED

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

    def _check_related(self, task_ids: Optional[list], scope: MemoryScope, project_id: Optional[int]) -> list[int]:
        ids = list(task_ids or [])
        if len(ids) > 50 or any(isinstance(i, bool) or not isinstance(i, int) for i in ids):
            raise ValidationFailed("related_tasks: up to 50 task ids")
        for i in ids:
            row = self.conn.execute("SELECT project_id FROM tasks WHERE id=?", (i,)).fetchone()
            if row is None:
                raise NotFoundError(f"related task {i} not found")
            if scope == MemoryScope.PROJECT and row[0] != project_id:
                raise PermissionDenied(f"task {i} belongs to another project (project boundary)")
        return ids

    @staticmethod
    def _iso(value: Optional[str], what: str) -> Optional[str]:
        if value in (None, ""):
            return None
        from datetime import datetime
        try:
            return datetime.fromisoformat(value).isoformat(timespec="seconds")
        except (TypeError, ValueError):
            raise ValidationFailed(f"{what} must be an ISO date or datetime") from None

    @staticmethod
    def _provenance(p: Principal, source_ref: str, **extra) -> dict[str, Any]:
        return {"principal": p.id, "principal_type": p.type.value, "verified": True,
                "source_ref": source_ref, "at": utcnow_iso(), **extra}

    # ---------------------------------------------------------------- writing
    def create(self, scope: MemoryScope, category: str, key: str, content: str, *, principal: Principal,
               source_ref: str = "", title: str = "", tags: Optional[list[str]] = None,
               project_id: Optional[int] = None, agent_id: Optional[str] = None,
               related_tasks: Optional[list[int]] = None, related_deliverables: Optional[list[str]] = None,
               review_after: Optional[str] = None, expires_at: Optional[str] = None) -> MemoryEntry:
        scope = MemoryScope(scope)
        if not key or not key.strip():
            raise ValidationFailed("memory key required")
        if len(content) > MAX_CONTENT:
            raise ValidationFailed("content too large")
        self._validate_target(scope, category, project_id, agent_id)
        if scope == MemoryScope.PROJECT:
            self._project_check("memory.write", principal, project_id)
        p, status = self._authorize(principal, scope, agent_id)
        tasks = self._check_related(related_tasks, scope, project_id)
        deliv = [d.strip() for d in (related_deliverables or []) if isinstance(d, str) and d.strip()][:50]
        review, expires = self._iso(review_after, "review_after"), self._iso(expires_at, "expires_at")
        prov = self._provenance(p, source_ref)
        now = utcnow_iso()
        with transaction(self.conn):
            try:
                cur = self.conn.execute(
                    """INSERT INTO memory_entries (scope,project_id,agent_id,category,key,title,content,tags,version,trust,
                       provenance,created_at,updated_at,verification_status,related_tasks,related_deliverables,
                       review_after,expires_at) VALUES (?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,?,?,?)""",
                    (scope.value, project_id, agent_id, category, key.strip(), title, content, json.dumps(tags or []),
                     _TRUST[status], json.dumps(prov), now, now, status.value, json.dumps(tasks), json.dumps(deliv),
                     review, expires))
            except sqlite3.IntegrityError:
                raise ConflictError(f"memory entry '{category}/{key}' already exists; use update()") from None
            eid = cur.lastrowid
            self._record_version(eid, 1, title, content, p.id, "created", prov)
            self._event(eid, None, status, p.id, "created")
            self._audit(p, "memory.created", eid, project_id, scope=scope.value, category=category, key=key,
                        trust=_TRUST[status], status=status.value)
            self._detect_conflicts(eid, p)
        return self._get(eid)

    def update(self, entry_id: int, content: str, *, principal: Principal, expected_version: int,
               source_ref: str = "", title: Optional[str] = None, tags: Optional[list[str]] = None,
               note: str = "") -> MemoryEntry:
        cur = self._get(entry_id)
        self._project_check("memory.write", principal, cur.project_id, f"memory:{entry_id}")
        if len(content) > MAX_CONTENT:
            raise ValidationFailed("content too large")
        if cur.verification_status == VS.SUPERSEDED:
            raise ValidationFailed(f"entry {entry_id} is superseded by #{cur.superseded_by} and can no longer change")
        p, status = self._authorize(principal, cur.scope, cur.agent_id)
        if cur.verification_status == VS.HUMAN_VERIFIED:
            if p.type is not PrincipalType.HUMAN:
                raise PermissionDenied("verified (authoritative) memory cannot be changed by agents or the system; "
                                       "propose a new entry and ask a human to supersede")
            self.identity.require_human(p, Permission.VERIFY_MEMORY)
            note = (note + "; " if note else "") + "verified entry edited - needs re-verification"
        if expected_version != cur.version:
            raise ConflictError(f"entry {entry_id} is at version {cur.version}, "
                                f"you edited version {expected_version}; re-read and merge")
        prov = self._provenance(p, source_ref)
        new_title = cur.title if title is None else title
        with transaction(self.conn):
            res = self.conn.execute(
                """UPDATE memory_entries SET title=?, content=?, tags=?, version=version+1, trust=?, provenance=?,
                   updated_at=?, verification_status=? WHERE id=? AND version=?""",
                (new_title, content, json.dumps(cur.tags if tags is None else tags), _TRUST[status], json.dumps(prov),
                 utcnow_iso(), status.value, entry_id, expected_version))
            if res.rowcount != 1:
                raise ConflictError(f"entry {entry_id} changed concurrently")
            self._record_version(entry_id, cur.version + 1, new_title, content, p.id, note or "updated", prov)
            self._audit(p, "memory.updated", entry_id, cur.project_id, version=cur.version + 1)
            if status != cur.verification_status:
                self._event(entry_id, cur.verification_status, status, p.id, note or "content edited")
                self._audit(p, "memory.provenance_changed", entry_id, cur.project_id, from_trust=cur.trust,
                            to_trust=_TRUST[status], from_status=cur.verification_status.value, to_status=status.value,
                            from_principal=cur.provenance.get("principal"), to_principal=p.id)
            self._detect_conflicts(entry_id, p)
        return self._get(entry_id)

    # ------------------------------------------------------------ verification
    def _set_status(self, entry: MemoryEntry, to: VS, who: Principal, note: str, action: str) -> MemoryEntry:
        prov = {**entry.provenance, f"{to.value}_by": who.id, f"{to.value}_at": utcnow_iso()}
        if to == VS.HUMAN_VERIFIED:                       # stable, documented keys
            prov["verified_by"], prov["verified_at"] = who.id, prov[f"{to.value}_at"]
        if to == VS.HUMAN_REVIEWED:
            prov["reviewed_by"], prov["reviewed_at"] = who.id, prov[f"{to.value}_at"]
        with transaction(self.conn):
            # Compare-and-set on the status AND version the caller actually looked at: a concurrent or stale caller must not
            # double-apply the move, nor certify content that was edited after it was read.
            res = self.conn.execute(
                "UPDATE memory_entries SET verification_status=?, trust=?, provenance=? "
                "WHERE id=? AND version=? AND verification_status=?",
                (to.value, _TRUST[to], json.dumps(prov), entry.id, entry.version, entry.verification_status.value))
            if res.rowcount != 1:
                raise ConflictError(f"entry {entry.id} changed while it was being {to.value.replace('_', ' ')}; re-read and retry")
            self._event(entry.id, entry.verification_status, to, who.id, note)
            self._audit(who, action, entry.id, entry.project_id, note=note)
            self._audit(who, "memory.provenance_changed", entry.id, entry.project_id, from_trust=entry.trust,
                        to_trust=_TRUST[to], from_status=entry.verification_status.value, to_status=to.value,
                        from_principal=entry.provenance.get("principal"), to_principal=who.id)
        return self._get(entry.id)

    def review(self, entry_id: int, principal: Principal, note: str = "") -> MemoryEntry:
        """An operator accepts an agent-generated / unverified entry as reasonable (not yet authoritative)."""
        if self.identity is None:
            raise ConfigurationError("MemoryManager has no IdentityService")
        who = self.identity.require_human(principal, Permission.OPERATE)
        cur = self._get(entry_id)
        self._project_check("memory.review", who, cur.project_id, f"memory:{entry_id}")
        if cur.verification_status not in (VS.UNVERIFIED, VS.AGENT_GENERATED):
            raise ValidationFailed(f"entry {entry_id} is already {cur.verification_status.value}")
        return self._set_status(cur, VS.HUMAN_REVIEWED, who, note, "memory.reviewed")

    def verify(self, entry_id: int, principal: Principal, note: str = "") -> MemoryEntry:
        """Certify an entry as authoritative. Only a verified human with verify_memory can do this."""
        if self.identity is None:
            raise ConfigurationError("MemoryManager has no IdentityService")
        who = self.identity.require_human(principal, Permission.VERIFY_MEMORY)
        cur = self._get(entry_id)
        self._project_check("memory.verify", who, cur.project_id, f"memory:{entry_id}")
        if cur.verification_status in (VS.HUMAN_VERIFIED, VS.SUPERSEDED):
            raise ValidationFailed(f"entry {entry_id} is already {cur.verification_status.value}")
        return self._set_status(cur, VS.HUMAN_VERIFIED, who, note, "memory.verified")

    def supersede(self, old_id: int, new_id: int, principal: Principal, note: str = "") -> MemoryEntry:
        """Mark `old` as replaced by `new` (same space). History is preserved; `old` becomes read-only."""
        if self.identity is None:
            raise ConfigurationError("MemoryManager has no IdentityService")
        who = self.identity.require_human(principal, Permission.VERIFY_MEMORY)
        old, new = self._get(old_id), self._get(new_id)
        self._project_check("memory.verify", who, old.project_id, f"memory:{old_id}")
        if old_id == new_id or (old.scope, old.project_id, old.agent_id) != (new.scope, new.project_id, new.agent_id):
            raise ValidationFailed("entries must be different and live in the same scope/project/agent")
        if VS.SUPERSEDED in (old.verification_status, new.verification_status):
            raise ValidationFailed("a superseded entry cannot supersede or be superseded again")
        prov = {**old.provenance, "superseded_by_entry": new_id, "superseded_by": who.id, "superseded_at": utcnow_iso()}
        a, b = sorted((old_id, new_id))
        with transaction(self.conn):
            now_old, now_new = self._get(old_id), self._get(new_id)                 # re-read under the write lock
            if (now_old.verification_status, now_old.version) != (old.verification_status, old.version)                     or now_new.version != new.version or VS.SUPERSEDED in (now_old.verification_status, now_new.verification_status):
                raise ConflictError(f"entry {old_id} or {new_id} changed while superseding; re-read and retry")
            self.conn.execute("UPDATE memory_entries SET verification_status='superseded', superseded_by=?, provenance=? "
                              "WHERE id=?", (new_id, json.dumps(prov), old_id))
            self._event(old_id, old.verification_status, VS.SUPERSEDED, who.id, note or f"superseded by #{new_id}")
            self.conn.execute(
                "UPDATE memory_conflicts SET status='resolved', resolved_by=?, resolution=?, resolved_at=? "
                "WHERE entry_a=? AND entry_b=? AND status='open'",
                (who.id, f"#{old_id} superseded by #{new_id}", utcnow_iso(), a, b))
            self._audit(who, "memory.superseded", old_id, old.project_id, superseded_by=new_id, note=note)
        return self._get(old_id)

    def import_markdown_file(self, path: str | Path, scope: MemoryScope, category: str, key: str,
                             principal: Principal, project_id: Optional[int] = None) -> MemoryEntry:
        """Create-or-update an entry from a Markdown file inside the allowed import folders."""
        if self.fs is None:
            raise ConfigurationError("MemoryManager has no FileAccessPolicy; imports are disabled")
        if getattr(self, "policy", None) is None:
            raise ConfigurationError("MemoryManager has no policy engine; imports are disabled")
        safe = self.policy.resolve_path(principal, "import", path, project_id=project_id, must_be="file",
                                        suffixes={".md"}, max_bytes=MAX_IMPORT_BYTES)
        text = safe.read_text(encoding="utf-8")
        existing = self.find(scope, category, key, project_id=project_id)
        if existing:
            return self.update(existing.id, text, principal=principal, expected_version=existing.version,
                               source_ref=safe.name, note="re-imported")
        return self.create(scope, category, key, text, principal=principal, source_ref=safe.name,
                           title=key, project_id=project_id)

    # ---------------------------------------------------------------- reading
    # ------------------------------------------------ project-aware access (central policy; see governance/policy_manager.py)
    READS = ("get", "list", "retrieve", "search", "history", "get_version", "verification_history", "conflicts",
             "conflict_report")

    def for_component(self, component: str) -> InfrastructureView:
        """Explicit trusted-infrastructure view: reads use a verified SYSTEM principal named after the component."""
        return InfrastructureView(self, component, self.READS, self.identity)

    def _project_check(self, key: str, principal, project_id: Optional[int], resource: str = "memory") -> None:
        policy = getattr(self, "policy", None)
        if policy is not None and project_id is not None:
            policy.authorize(key, principal, project_id, resource=resource)

    def _can_read(self, principal, project_id: Optional[int], cache: dict) -> bool:
        policy = getattr(self, "policy", None)
        if project_id is None or policy is None or policy.access is None:
            return True
        if project_id not in cache:
            try:
                policy.authorize("memory.read", principal, project_id, resource="memory")
                cache[project_id] = True
            except (PermissionDenied, AuthenticationError, NotFoundError):     # NotFound: the project was deleted
                cache[project_id] = False
        return cache[project_id]

    def _get(self, entry_id: int, *, project_id: Optional[int] = None) -> MemoryEntry:
        """Unchecked accessor for the manager's own use. With project_id, entries of any other project are invisible."""
        r = self.conn.execute("SELECT * FROM memory_entries WHERE id=?", (entry_id,)).fetchone()
        if r is None or (project_id is not None and r["project_id"] != project_id):
            raise NotFoundError(f"memory entry {entry_id} not found")
        return _entry(r)

    def get(self, entry_id: int, *, project_id: Optional[int] = None, principal=None) -> MemoryEntry:
        """`principal=None` is an anonymous caller: project memory of members-only projects is refused."""
        entry = self._get(entry_id, project_id=project_id)
        self._project_check("memory.read", principal, entry.project_id, f"memory:{entry_id}")
        return entry

    def find(self, scope: MemoryScope, category: str, key: str, project_id: Optional[int] = None,
             agent_id: Optional[str] = None) -> Optional[MemoryEntry]:
        r = self.conn.execute(
            """SELECT * FROM memory_entries WHERE scope=? AND category=? AND key=?
               AND IFNULL(project_id,0)=? AND IFNULL(agent_id,'')=?""",
            (MemoryScope(scope).value, category, key, project_id or 0, agent_id or "")).fetchone()
        return _entry(r) if r else None

    def list(self, scope: Optional[MemoryScope] = None, category: Optional[str] = None,
             project_id: Optional[int] = None, agent_id: Optional[str] = None, principal=None) -> list[MemoryEntry]:
        self._project_check("memory.read", principal, project_id)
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
        cache: dict = {}
        return [e for e in (_entry(r) for r in self.conn.execute(f"SELECT * FROM memory_entries{where} ORDER BY id", args))
                if self._can_read(principal, e.project_id, cache)]

    def retrieve(self, *, project_id: Optional[int] = None, agent_id: Optional[str] = None,
                 scope: Optional[MemoryScope] = None, category: Optional[str] = None, keyword: Optional[str] = None,
                 task_id: Optional[int] = None, min_verification: Optional[VS] = None,
                 statuses: Optional[list[VS]] = None, trust_level: Optional[str] = None, version: Optional[int] = None,
                 include_studio: bool = True, include_superseded: bool = False, include_expired: bool = False,
                 recent_first: bool = True, limit: int = 20, principal=None) -> list[MemoryEntry]:
        """The single retrieval path. Pass the caller's verified `principal` (dashboard, services acting for a person) to
        enforce project membership; in-process infrastructure (runtime context building) may omit it. Visibility = studio (optional) + the given project and/or agent ONLY, so one
        project's private memory is never returned for another. With a keyword, results are ranked by FTS5 bm25."""
        if project_id is not None and getattr(self, "policy", None) is not None:
            if principal is None:
                self._project_check("memory.read", None, project_id)          # anonymous: legacy open projects only
            else:
                self.policy.enforce("data", "read_memory", principal=principal, project_id=project_id,
                                    attrs={"scope": "project", "memory_project_id": project_id})
        visible, args = [], []
        if include_studio:
            visible.append("m.scope='studio'")
        if project_id is not None:
            visible.append("(m.scope='project' AND m.project_id=?)")
            args.append(project_id)
        if agent_id is not None:
            visible.append("(m.scope='agent' AND m.agent_id=?)")
            args.append(agent_id)
        if not visible:
            return []
        sql = "SELECT m.* FROM memory_entries m"
        where = ["(" + " OR ".join(visible) + ")"]
        order = "m.updated_at DESC, m.id DESC" if recent_first else "m.updated_at ASC, m.id ASC"
        if keyword is not None:
            q = fts_query(keyword)
            if q is None:
                return []
            sql += " JOIN memory_fts f ON f.rowid = m.id"
            where.append("memory_fts MATCH ?")
            args.append(q)
            order = "bm25(memory_fts), " + order
        if scope:
            where.append("m.scope=?")
            args.append(MemoryScope(scope).value)
        if category:
            where.append("m.category=?")
            args.append(category)
        if task_id is not None:
            where.append("EXISTS (SELECT 1 FROM json_each(m.related_tasks) WHERE value=?)")
            args.append(task_id)
        if trust_level:
            where.append("m.trust=?")
            args.append(trust_level)
        if version is not None:
            where.append("m.version=?")
            args.append(version)
        if min_verification is not None:
            ok = [s.value for s, r in _RANK.items() if r >= _RANK[min_verification]]
            where.append(f"m.verification_status IN ({','.join('?' * len(ok))})")
            args += ok
        if statuses:
            where.append(f"m.verification_status IN ({','.join('?' * len(statuses))})")
            args += [VS(s).value for s in statuses]
        if not include_superseded:
            where.append("m.verification_status<>'superseded'")
        if not include_expired:
            where.append("(m.expires_at IS NULL OR m.expires_at > ?)")
            args.append(utcnow_iso())
        rows = self.conn.execute(f"{sql} WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ?",
                                 [*args, max(1, min(limit, 200))]).fetchall()
        return [_entry(r) for r in rows]

    def search(self, text: str, project_id: Optional[int] = None, agent_id: Optional[str] = None,
               include_studio: bool = True, unverified_only: bool = False, principal=None) -> list[MemoryEntry]:
        """Keyword search (FTS5). `unverified_only` = nothing a human has reviewed yet."""
        return self.retrieve(project_id=project_id, agent_id=agent_id, keyword=text, include_studio=include_studio,
                             statuses=[VS.UNVERIFIED, VS.AGENT_GENERATED] if unverified_only else None,
                             include_superseded=True, include_expired=True, recent_first=False, limit=200,
                             principal=principal)

    def semantic_search(self, text: str, **kw) -> list[MemoryEntry]:
        """Interface only: needs an EmbeddingProvider. Raises ProviderDisabled while none is configured."""
        self.semantic.embed([text])
        raise ProviderDisabled("semantic retrieval is not implemented")

    def due_for_review(self, now: Optional[str] = None, project_id: Optional[int] = None) -> list[MemoryEntry]:
        q, a = ("SELECT * FROM memory_entries WHERE review_after IS NOT NULL AND review_after <= ? "
                "AND verification_status<>'superseded'"), [now or utcnow_iso()]
        if project_id is not None:
            q, a = q + " AND (project_id=? OR scope='studio')", [*a, project_id]
        return [_entry(r) for r in self.conn.execute(q + " ORDER BY review_after", a)]

    def history(self, entry_id: int, principal=None) -> list[MemoryVersion]:
        self.get(entry_id, principal=principal)
        out = []
        for r in self.conn.execute("SELECT * FROM memory_versions WHERE entry_id=? ORDER BY version", (entry_id,)):
            d = dict(r)
            d["provenance"] = json.loads(d["provenance"])
            out.append(MemoryVersion(**d))
        return out

    def get_version(self, entry_id: int, version: int, principal=None) -> MemoryVersion:
        for v in self.history(entry_id, principal):
            if v.version == version:
                return v
        raise NotFoundError(f"entry {entry_id} has no version {version}")

    def verification_history(self, entry_id: int, principal=None) -> list[dict]:
        self.get(entry_id, principal=principal)
        return [dict(r) for r in self.conn.execute(
            "SELECT from_status, to_status, actor, note, at FROM memory_verification_events WHERE entry_id=? ORDER BY id",
            (entry_id,))]

    # --------------------------------------------------------------- conflicts
    def find_conflicts(self, scope: MemoryScope = MemoryScope.PROJECT,
                       project_id: Optional[int] = None) -> list[list[MemoryEntry]]:
        """Heuristic view (same title, different content) over live entries, computed on demand."""
        groups: dict[str, list[MemoryEntry]] = {}
        for e in self.list(scope=scope, project_id=project_id):
            if e.title.strip() and e.verification_status != VS.SUPERSEDED:
                groups.setdefault(e.title.strip().lower(), []).append(e)
        return [g for g in groups.values() if len(g) > 1 and len({x.content for x in g}) > 1]

    def _detect_conflicts(self, entry_id: int, actor) -> None:
        e = self._get(entry_id)
        if not e.title.strip() or e.verification_status == VS.SUPERSEDED:
            return
        rows = self.conn.execute(
            """SELECT id, content FROM memory_entries WHERE scope=? AND IFNULL(project_id,0)=? AND IFNULL(agent_id,'')=?
               AND LOWER(title)=LOWER(?) AND id<>? AND verification_status<>'superseded'""",
            (e.scope.value, e.project_id or 0, e.agent_id or "", e.title.strip(), entry_id)).fetchall()
        for r in rows:
            if r["content"] == e.content:
                continue
            a, b = sorted((entry_id, r["id"]))
            cur = self.conn.execute(
                """INSERT OR IGNORE INTO memory_conflicts (scope,project_id,agent_id,entry_a,entry_b,kind,description,
                   status,detected_at) VALUES (?,?,?,?,?,?,?,'open',?)""",
                (e.scope.value, e.project_id, e.agent_id, a, b, "title_content_mismatch",
                 f"entries #{a} and #{b} share the title '{e.title.strip()}' but their content differs", utcnow_iso()))
            if cur.rowcount:
                self._audit(actor, "memory.conflict_detected", cur.lastrowid, e.project_id, entries=[a, b])

    def conflicts(self, project_id: Optional[int] = None, status: Optional[str] = "open",
                  principal=None) -> list[MemoryConflict]:
        self._project_check("memory.read", principal, project_id)
        q, a = "SELECT * FROM memory_conflicts WHERE 1=1", []
        if project_id is not None:
            q, a = q + " AND (project_id=? OR project_id IS NULL)", [*a, project_id]
        if status:
            q, a = q + " AND status=?", [*a, status]
        cache: dict = {}
        return [c for c in (MemoryConflict(**dict(r)) for r in self.conn.execute(q + " ORDER BY id", a))
                if self._can_read(principal, c.project_id, cache)]

    def conflict_report(self, project_id: Optional[int] = None, status: Optional[str] = "open", principal=None) -> list[dict]:
        """Structured report for human review: both versions side by side with their trust and a recommendation."""
        out = []
        for c in self.conflicts(project_id, status, principal):
            sides = []
            for eid in (c.entry_a, c.entry_b):
                e = self._get(eid)
                sides.append({"id": e.id, "category": e.category, "key": e.key, "title": e.title, "version": e.version,
                              "verification_status": e.verification_status.value, "trust": e.trust,
                              "author": e.provenance.get("principal"), "updated_at": e.updated_at,
                              "content_excerpt": e.content[:300]})
            ranks = [_RANK[VS(s["verification_status"])] for s in sides]
            if ranks[0] == ranks[1]:
                rec = "Both entries have the same verification level: a human must decide which one is canonical."
            else:
                keep = sides[0] if ranks[0] > ranks[1] else sides[1]
                rec = (f"Entry #{keep['id']} has the higher verification level ({keep['verification_status']}); "
                       "keeping it is the likely resolution, but a human must confirm.")
            out.append({"conflict_id": c.id, "scope": c.scope, "project_id": c.project_id, "kind": c.kind,
                        "description": c.description, "status": c.status, "detected_at": c.detected_at,
                        "entries": sides, "recommendation": rec})
        return out

    def resolve_conflict(self, conflict_id: int, principal: Principal, keep_entry_id: int, note: str = "") -> MemoryConflict:
        """A human keeps one side; the other is superseded (history preserved). Nothing is deleted."""
        who = self.identity.require_human(principal, Permission.VERIFY_MEMORY)
        row = self.conn.execute("SELECT * FROM memory_conflicts WHERE id=?", (conflict_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"conflict {conflict_id} not found")
        c = MemoryConflict(**dict(row))
        self._project_check("memory.verify", who, c.project_id, f"conflict:{conflict_id}")
        if c.status != "open":
            raise ValidationFailed(f"conflict {conflict_id} is already {c.status}")
        if keep_entry_id not in (c.entry_a, c.entry_b):
            raise ValidationFailed("keep_entry_id must be one of the conflicting entries")
        other = c.entry_b if keep_entry_id == c.entry_a else c.entry_a
        with transaction(self.conn):
            self.supersede(other, keep_entry_id, who, note or f"conflict {conflict_id} resolved")
            self.conn.execute("UPDATE memory_conflicts SET resolution=? WHERE id=?",
                              (f"kept #{keep_entry_id}: {note}".strip(), conflict_id))
        return MemoryConflict(**dict(self.conn.execute("SELECT * FROM memory_conflicts WHERE id=?", (conflict_id,)).fetchone()))

    def dismiss_conflict(self, conflict_id: int, principal: Principal, note: str) -> MemoryConflict:
        who = self.identity.require_human(principal, Permission.VERIFY_MEMORY)
        row = self.conn.execute("SELECT project_id FROM memory_conflicts WHERE id=?", (conflict_id,)).fetchone()
        if row is not None:
            self._project_check("memory.verify", who, row[0], f"conflict:{conflict_id}")
        if not note.strip():
            raise ValidationFailed("a reason is required to dismiss a conflict")
        with transaction(self.conn):
            res = self.conn.execute(
                "UPDATE memory_conflicts SET status='dismissed', resolved_by=?, resolution=?, resolved_at=? "
                "WHERE id=? AND status='open'", (who.id, note.strip(), utcnow_iso(), conflict_id))
            if res.rowcount != 1:
                raise ValidationFailed(f"conflict {conflict_id} is not open")
            self._audit(who, "memory.conflict_dismissed", conflict_id, None, note=note.strip())
        return MemoryConflict(**dict(self.conn.execute("SELECT * FROM memory_conflicts WHERE id=?", (conflict_id,)).fetchone()))

    # ---------------------------------------------------------------- helpers
    def _record_version(self, entry_id, version, title, content, author, note, prov) -> None:
        self.conn.execute(
            """INSERT INTO memory_versions (entry_id,version,title,content,updated_by,note,provenance,at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (entry_id, version, title, content, author, note, json.dumps(prov), utcnow_iso()))

    def _event(self, entry_id: int, frm, to, actor: str, note: str) -> None:
        self.conn.execute(
            "INSERT INTO memory_verification_events (entry_id,from_status,to_status,actor,note,at) VALUES (?,?,?,?,?,?)",
            (entry_id, frm.value if frm else None, to.value, actor, note, utcnow_iso()))

    def _audit(self, actor, action, entity_id, project_id=None, **details) -> None:
        if self.audit:
            self.audit.log(actor, action, "memory", str(entity_id), category="memory", details=details,
                           project_id=project_id)
