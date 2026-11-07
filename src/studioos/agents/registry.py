"""Agent registry: validate, register, version, look up, and manage agent definitions.

Registering an agent records a *definition*. It does not start any AI process. Lifecycle state
(REGISTERED/READY/BUSY/PAUSED/DISABLED/ERROR) is managed by `LifecycleManager`.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Optional

import yaml
from pydantic import ValidationError

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import NotFoundError, PermissionDenied, ValidationFailed
from ..core.identity import Actor, actor_name
from ..core.models import AgentRecord, AgentState, AgentStatus
from ..core.permissions import AgentPermission
from .lifecycle import LifecycleManager
from .schemas import AgentDefinition

MAX_DEFINITION_BYTES = 200_000


def _hash(d: AgentDefinition) -> str:
    return hashlib.sha256(d.model_dump_json(exclude={"status"}).encode("utf-8")).hexdigest()[:16]


class AgentRegistry:
    def __init__(self, conn: sqlite3.Connection, definitions_dir: Optional[Path] = None, audit=None, identity=None):
        self.conn = conn
        self.definitions_dir = Path(definitions_dir) if definitions_dir else None
        self.audit = audit
        self.identity = identity
        self.lifecycle = LifecycleManager(conn, audit, identity)

    # ---- loading / validation
    def load_definition_file(self, path: Path) -> AgentDefinition:
        path = Path(path)
        if not path.is_file() or path.stat().st_size > MAX_DEFINITION_BYTES:
            raise ValidationFailed(f"definition missing or too large: {path}")
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as e:
            raise ValidationFailed(f"invalid YAML in {path.name}: {e}") from e
        if not isinstance(data, dict):
            raise ValidationFailed(f"{path.name}: definition must be a mapping")
        if data.get("id") != path.parent.name:
            raise ValidationFailed(f"{path}: id '{data.get('id')}' must equal folder name")
        ifile = data.get("instructions_file")
        if ifile:
            target = (path.parent / ifile).resolve()
            if path.parent.resolve() not in target.parents:
                raise ValidationFailed(f"{path.name}: instructions_file escapes its folder")
            if not target.is_file() or target.stat().st_size > MAX_DEFINITION_BYTES:
                raise ValidationFailed(f"{path.name}: instructions file missing or too large")
            data["instructions"] = target.read_text(encoding="utf-8")
        try:
            return AgentDefinition(**data)
        except ValidationError as e:
            problems = "; ".join(f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors())
            raise ValidationFailed(f"{path.name}: invalid agent definition ({problems})") from e

    def load_directory(self, directory: Optional[Path] = None, actor: str = "system") -> list[AgentDefinition]:
        base = Path(directory or self.definitions_dir or "")
        if not base.is_dir():
            raise ValidationFailed(f"agents directory not found: {base}")
        self.definitions_dir = base
        defs = [self.load_definition_file(p) for p in sorted(base.glob("*/profile.yaml"))]
        ids = [d.id for d in defs]
        if len(ids) != len(set(ids)):
            raise ValidationFailed("duplicate agent ids")
        return [self.register(d, actor=actor) for d in defs]

    # ---- registration / lookup
    def register(self, definition: AgentDefinition, actor: Actor = "system") -> AgentDefinition:
        existing = self.conn.execute("SELECT status FROM agents WHERE id=?", (definition.id,)).fetchone()
        status = existing["status"] if existing else definition.status.value
        stored = definition.model_copy(update={"status": AgentStatus(status)})
        with transaction(self.conn):
            self.conn.execute(
                """INSERT INTO agents (id,name,department,role,mission,version,status,
                   instructions_path,definition,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name, department=excluded.department,
                   role=excluded.role, mission=excluded.mission, version=excluded.version,
                   instructions_path=excluded.instructions_path, definition=excluded.definition,
                   updated_at=excluded.updated_at""",
                (stored.id, stored.name, stored.department, stored.role, stored.mission,
                 stored.version, status, stored.instructions_file or "",
                 stored.model_dump_json(), utcnow_iso()))
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO agent_versions (agent_id,version,content_hash,definition,recorded_by,at) "
                "VALUES (?,?,?,?,?,?)", (stored.id, stored.version, _hash(stored), stored.model_dump_json(),
                                         actor_name(actor), utcnow_iso()))
            if self.audit:
                self.audit.log(actor, "agent.registered", "agent", stored.id, category="agent",
                               details={"version": stored.version, "updated": bool(existing),
                                        "new_version_recorded": cur.rowcount == 1})
            if not existing:                                  # a brand-new agent leaves REGISTERED immediately
                to = AgentState.READY if definition.status == AgentStatus.ACTIVE else AgentState.DISABLED
                self.lifecycle.transition(stored.id, to, self.identity.issue_system("registry") if self.identity else "system:registry",
                                           "definition loaded")
        return self.get(definition.id)

    def get(self, agent_id: str) -> AgentDefinition:
        r = self.conn.execute("SELECT definition, status FROM agents WHERE id=?", (agent_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"agent '{agent_id}' not found")
        d = AgentDefinition(**json.loads(r["definition"]))
        return d.model_copy(update={"status": AgentStatus(r["status"])})

    def get_record(self, agent_id: str) -> AgentRecord:
        return self.lifecycle.record(agent_id)

    def list(self, status: Optional[AgentStatus] = None, department: Optional[str] = None,
             state: Optional[AgentState] = None) -> list[AgentDefinition]:
        clauses, args = [], []
        if status:
            clauses.append("status=?")
            args.append(status.value)
        if department:
            clauses.append("department=?")
            args.append(department)
        if state:
            clauses.append("lifecycle_state=?")
            args.append(state.value)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        ids = [r[0] for r in self.conn.execute(f"SELECT id FROM agents{where} ORDER BY id", args)]
        return [self.get(i) for i in ids]

    def list_records(self) -> list[AgentRecord]:
        return [self.lifecycle.record(r[0]) for r in self.conn.execute("SELECT id FROM agents ORDER BY id")]

    def versions(self, agent_id: str) -> list[dict]:
        self.get(agent_id)
        return [dict(r) for r in self.conn.execute(
            "SELECT version, content_hash, recorded_by, at FROM agent_versions WHERE agent_id=? ORDER BY id", (agent_id,))]

    # ---- lifecycle (restrictive moves are open; restoring capability needs a verified human)
    def activate(self, agent_id: str, actor: Actor = "human", reason: str = "activated") -> AgentRecord:
        """Enable a disabled/paused/errored agent. Needs a verified human with `operate`."""
        return self.lifecycle.transition(agent_id, AgentState.READY, actor, reason)

    def deactivate(self, agent_id: str, actor: Actor = "human", reason: str = "deactivated") -> AgentRecord:
        return self.lifecycle.transition(agent_id, AgentState.DISABLED, actor, reason)

    def pause(self, agent_id: str, actor: Actor = "human", reason: str = "paused") -> AgentRecord:
        return self.lifecycle.transition(agent_id, AgentState.PAUSED, actor, reason)

    def resume(self, agent_id: str, actor: Actor = "human", reason: str = "resumed") -> AgentRecord:
        return self.lifecycle.transition(agent_id, AgentState.READY, actor, reason)

    # ---- instructions / permissions
    def instructions(self, agent_id: str) -> str:
        return self.get(agent_id).instructions

    def has_permission(self, agent_id: str, permission: AgentPermission) -> bool:
        a = self.get(agent_id)
        return a.status == AgentStatus.ACTIVE and permission.value in a.permissions

    def require_permission(self, agent_id: str, permission: AgentPermission) -> None:
        a = self.get(agent_id)
        if a.status != AgentStatus.ACTIVE:
            raise PermissionDenied(f"agent '{agent_id}' is inactive")
        if permission.value not in a.permissions:
            raise PermissionDenied(f"agent '{agent_id}' lacks permission '{permission.value}'")
