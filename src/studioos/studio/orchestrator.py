"""StudioOrchestrator: composition root. Wires every subsystem; it records and coordinates,
and never executes agent work or claims that it did."""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Optional

from ..agents.execution_adapter import ExecutionAdapter
from ..agents.registry import AgentRegistry
from ..core.config import Settings, load_settings
from ..core.database import init_db
from ..core.fs_policy import FileAccessPolicy
from ..core.identity import IdentityService, Permission, Principal
from ..core.models import Project
from ..core.exceptions import ValidationFailed
from ..governance.approval_manager import ApprovalManager
from ..governance.audit_manager import AuditManager
from ..governance.budget_manager import BudgetManager
from ..governance.policy_manager import PolicyManager
from ..integrations.unity.records import UnityRecords
from ..memory.memory_manager import MemoryManager
from ..providers import (ClaudeAssistedProvider, DeterministicProvider, ExternalApiProvider,
                         ProviderRegistry)
from ..tasks.task_manager import TaskManager
from ..workflows.workflow_engine import WorkflowEngine
from ..workflows.workflow_registry import WorkflowRegistry
from .event_manager import EventManager
from .report_manager import ReportManager
from .scheduler import Scheduler

log = logging.getLogger("studioos.orchestrator")
DEMO_PROJECT_NAME = "[DEMO] Sample RPG - illustrative data, not real production"


class StudioOrchestrator:
    def __init__(self, conn: sqlite3.Connection, settings: Optional[Settings] = None):
        self.conn = conn
        self.settings = settings or load_settings()
        self.events = EventManager()
        self.identity = IdentityService(conn, session_ttl_minutes=self.settings.session_ttl_minutes)
        self.audit = AuditManager(conn, identity=self.identity)
        self.identity.audit = self.audit
        self.fs = FileAccessPolicy.from_settings(self.settings)
        self.agents = AgentRegistry(conn, self.settings.agents_dir, audit=self.audit)
        self.approvals = ApprovalManager(conn, audit=self.audit, identity=self.identity)
        self.policy = PolicyManager(self.approvals)
        self.tasks = TaskManager(conn, self.agents, audit=self.audit, approvals=self.approvals,
                                 events=self.events, identity=self.identity)
        self.budget = BudgetManager(conn, self.tasks, self.approvals, audit=self.audit, identity=self.identity,
                                    default_currency=self.settings.default_currency)
        self.memory = MemoryManager(conn, audit=self.audit, agents=self.agents, identity=self.identity,
                                    fs=self.fs)
        self.workflow_registry = WorkflowRegistry()
        self.workflows = WorkflowEngine(conn, self.tasks, self.workflow_registry,
                                        audit=self.audit, events=self.events)
        self.events.subscribe("task.status_changed", self.workflows.on_task_changed)
        self.providers = ProviderRegistry()
        self.providers.register(DeterministicProvider())
        self.providers.register(ClaudeAssistedProvider())
        self.providers.register(ExternalApiProvider(
            enabled_by_config=self.settings.external_api_enabled,
            has_credentials=self.settings.anthropic_api_key is not None))
        self.executions = ExecutionAdapter(
            conn, self.tasks, self.agents, self.providers, audit=self.audit,
            default_timeout=self.settings.execution_timeout_seconds,
            default_model=self.settings.default_model, mode_lookup=self.workflows.mode_for_task,
            identity=self.identity, approvals=self.approvals)
        self.scheduler = Scheduler(self.tasks)
        self.unity = UnityRecords(conn, self.tasks, audit=self.audit, identity=self.identity, fs=self.fs)
        self.reports = ReportManager(conn, self.tasks, self.budget, self.approvals, self.agents,
                                     self.audit, self.workflows, self.executions, self.scheduler, self.memory)

    # ----------------------------------------------------------- construction
    @classmethod
    def from_settings(cls, settings: Optional[Settings] = None) -> "StudioOrchestrator":
        s = settings or load_settings()
        o = cls(init_db(s.db_path), s)
        o.bootstrap()
        return o

    def bootstrap(self) -> None:
        """Load agent definitions and workflow definitions (idempotent)."""
        if self.settings.agents_dir.is_dir():
            self.agents.load_directory(self.settings.agents_dir)
        self.workflow_registry.agent_registry = self.agents
        self.workflow_registry.load_directory()

    # ------------------------------------------------------------- operations
    def set_log_level(self, level: str, actor) -> str:
        actor = self.identity.require_human(actor, Permission.OPERATE)   # configuration needs a verified human
        level = level.upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ValidationFailed(f"invalid log level '{level}'")
        old = logging.getLogger("studioos").level
        logging.getLogger("studioos").setLevel(level)
        self.audit.log(actor, "config.log_level_changed", "settings", "log_level", category="config",
                       details={"from": logging.getLevelName(old), "to": level})
        return level

    def agent_principal(self, agent_id: str) -> Principal:
        """Issue an AGENT principal for a registered, active agent. Trusted infrastructure only:
        agents never receive human authority and cannot mint principals themselves."""
        from ..core.models import AgentStatus
        if self.agents.get(agent_id).status != AgentStatus.ACTIVE:
            raise ValidationFailed(f"agent '{agent_id}' is not active")
        return self.identity.issue_agent(agent_id)

    def unity_validate(self, raw_path: str):
        """Validate a Unity project folder; the path must be inside the allowed Unity roots."""
        from ..integrations.unity import validate_project
        return validate_project(self.fs.resolve("unity", raw_path, must_be="dir"))

    def unity_inspect(self, raw_path: str) -> dict:
        from ..integrations.unity import inspect_source_structure
        return inspect_source_structure(self.fs.resolve("unity", raw_path, must_be="dir"))

    def seed_demo(self, actor: Principal) -> Project:
        """Create a clearly-labelled demo project with a planning-only workflow. Idempotent.
        Requires a verified human operator."""
        actor = self.identity.require_human(actor, Permission.OPERATE)
        for p in self.tasks.list_projects():
            if p.name == DEMO_PROJECT_NAME:
                return p
        project = self.tasks.create_project(
            DEMO_PROJECT_NAME, "Demo data. Tasks are planned only; no work has been executed.",
            is_demo=True, actor=actor)
        run = self.workflows.initialize("RPG_GAME_PRODUCTION", project.id, actor, mode="planning_only")
        self.workflows.start(run.id, actor)
        return project

    def close(self) -> None:
        self.conn.close()
