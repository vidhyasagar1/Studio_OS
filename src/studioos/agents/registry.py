"""Agent registry: validate, register, look up, (de)activate agent definitions.

Registering an agent records a *definition*. It does not start any AI process.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Optional

import yaml
from pydantic import ValidationError

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import NotFoundError, PermissionDenied, ValidationFailed
from ..core.models import AgentStatus
from ..core.permissions import AgentPermission
from .schemas import AgentDefinition

MAX_DEFINITION_BYTES = 200_000


class AgentRegistry:
    def __init__(self, conn: sqlite3.Connection, definitions_dir: Optional[Path] = None, audit=None):
        self.conn = conn
        self.definitions_dir = Path(definitions_dir) if definitions_dir else None
        self.audit = audit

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
            raise ValidationFailed(f"{path.name}: {e}") from e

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
    def register(self, definition: AgentDefinition, actor: str = "system") -> AgentDefinition:
        existing = self.conn.execute("SELECT status FROM agents WHERE id=?", (definition.id,)).fetchone()
        # re-registering keeps an operator-chosen status instead of resetting it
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
            if self.audit:
                self.audit.log(actor, "agent.registered", "agent", stored.id, category="agent",
                               details={"version": stored.version, "updated": bool(existing)})
        return self.get(definition.id)

    def get(self, agent_id: str) -> AgentDefinition:
        r = self.conn.execute("SELECT definition, status FROM agents WHERE id=?", (agent_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"agent '{agent_id}' not found")
        d = AgentDefinition(**json.loads(r["definition"]))
        return d.model_copy(update={"status": AgentStatus(r["status"])})

    def list(self, status: Optional[AgentStatus] = None, department: Optional[str] = None) -> list[AgentDefinition]:
        clauses, args = [], []
        if status:
            clauses.append("status=?")
            args.append(status.value)
        if department:
            clauses.append("department=?")
            args.append(department)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        ids = [r[0] for r in self.conn.execute(f"SELECT id FROM agents{where} ORDER BY id", args)]
        return [self.get(i) for i in ids]

    # ---- activation
    def _set_status(self, agent_id: str, status: AgentStatus, actor: str) -> AgentDefinition:
        self.get(agent_id)
        with transaction(self.conn):
            self.conn.execute("UPDATE agents SET status=?, updated_at=? WHERE id=?",
                              (status.value, utcnow_iso(), agent_id))
            if self.audit:
                self.audit.log(actor, f"agent.{status.value}", "agent", agent_id, category="agent")
        return self.get(agent_id)

    def activate(self, agent_id: str, actor: str = "human") -> AgentDefinition:
        return self._set_status(agent_id, AgentStatus.ACTIVE, actor)

    def deactivate(self, agent_id: str, actor: str = "human") -> AgentDefinition:
        return self._set_status(agent_id, AgentStatus.INACTIVE, actor)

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
