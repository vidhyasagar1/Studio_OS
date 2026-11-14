"""StudioOrchestrator: composition root. Wires every subsystem; it records and coordinates,
and never executes agent work or claims that it did."""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Optional

from ..agents.execution_adapter import ExecutionAdapter
from ..agents.messaging import AgentMessaging
from ..agents.registry import AgentRegistry
from ..agents.runtime import AgentRuntime
from ..core.config import Settings, load_settings
from ..core.database import init_db
from ..core.fs_policy import FileAccessPolicy
from ..core.identity import IdentityService, Permission, Principal
from ..core.models import Project
from ..core.exceptions import ValidationFailed
from ..governance.approval_manager import ApprovalManager
from ..core.backup_service import BackupService
from ..governance.audit_manager import AuditManager, load_anchor_key
from ..governance.budget_manager import BudgetManager
from ..governance.project_access import ProjectAccess
from ..governance.policy_manager import PolicyManager
from ..integrations.unity.records import UnityRecords
from ..integrations.unity.registry import UnityRegistry
from ..integrations.unity.runner import UnityRunner
from ..production.deliverables import DeliverableService
from ..providers.activation import ProviderActivation
from ..production.quality import QualityService
from ..production.recovery import RecoveryService
from ..production.release import ReleaseService
from ..memory.memory_manager import MemoryManager
from ..providers import (AnthropicProvider, OpenAIProvider, ClaudeAssistedProvider, DeterministicProvider, ExternalApiProvider,
                         LocalModelProvider, ProviderRegistry)
from ..tasks.task_manager import TaskManager
from ..workflows.workflow_engine import WorkflowEngine
from ..workflows.workflow_registry import WorkflowRegistry
from .director import StudioDirectorService
from .event_manager import EventManager
from .security_insights import SecurityInsights
from .insights import StudioInsights
from .deletion import DeletionService
from .projects import ProjectService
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
        self.audit = AuditManager(conn, identity=self.identity,
                                  anchor_key=load_anchor_key(Path(self.settings.db_path).parent / "audit_anchor.key"))
        self.identity.audit = self.audit
        self.fs = FileAccessPolicy.from_settings(self.settings)
        self.agents = AgentRegistry(conn, self.settings.agents_dir, audit=self.audit, identity=self.identity)
        self.approvals = ApprovalManager(conn, audit=self.audit, identity=self.identity,
                                         owner_spend_threshold=self.settings.spend_owner_threshold)
        self.policy = PolicyManager(self.approvals, audit=self.audit, identity=self.identity, agents=self.agents,
                                    settings=self.settings, fs=self.fs)
        self.tasks = TaskManager(conn, self.agents, audit=self.audit, approvals=self.approvals,
                                 events=self.events, identity=self.identity)
        self.policy.tasks = self.tasks.for_component("policy")
        self.access = ProjectAccess(conn, self.identity, audit=self.audit)
        self.policy.access = self.access
        self.tasks.access = self.access
        self.tasks.policy = self.policy
        self.approvals.policy = self.policy
        self.identity.policy = self.policy
        self.audit.policy = self.policy
        self.agents.lifecycle.policy = self.policy
        self.budget = BudgetManager(conn, self.tasks.for_component("budget"), self.approvals, audit=self.audit, identity=self.identity,
                                    default_currency=self.settings.default_currency, policy=self.policy)
        self.memory = MemoryManager(conn, audit=self.audit, agents=self.agents, identity=self.identity,
                                    fs=self.fs, tasks=self.tasks.for_component("memory"))
        self.workflow_registry = WorkflowRegistry()
        self.workflows = WorkflowEngine(conn, self.tasks.for_component("workflow"), self.workflow_registry,
                                        audit=self.audit, events=self.events)
        self.events.subscribe("task.status_changed", self.workflows.on_task_changed)
        self.workflows.policy = self.policy
        self.workflows.identity = self.identity
        self.providers = ProviderRegistry()
        self.providers.register(DeterministicProvider())
        self.providers.register(ClaudeAssistedProvider())
        self.providers.register(ExternalApiProvider(
            enabled_by_config=self.settings.external_api_enabled,
            has_credentials=self.settings.anthropic_api_key is not None))
        self.providers.register(LocalModelProvider(self.settings.local_model_endpoint, default_model=self.settings.default_model))
        self.providers.register(AnthropicProvider(enabled_by_config=self.settings.external_api_enabled,
                                                  api_key=self.settings.anthropic_api_key,
                                                  default_model=self.settings.default_model))
        self.providers.register(OpenAIProvider(enabled_by_config=self.settings.external_api_enabled,
                                               api_key=self.settings.openai_api_key,
                                               default_model=self.settings.default_model))
        self.executions = ExecutionAdapter(
            conn, self.tasks.for_component("execution"), self.agents, self.providers, audit=self.audit,
            default_timeout=self.settings.execution_timeout_seconds,
            default_model=self.settings.default_model, mode_lookup=self.workflows.mode_for_task,
            identity=self.identity, approvals=self.approvals)
        self.runtime = AgentRuntime(conn, self.tasks.for_component("runtime"), self.agents, self.executions, self.identity,
                                    audit=self.audit, policy=self.policy, memory=self.memory.for_component("runtime"))
        self.messaging = AgentMessaging(conn, self.agents, self.tasks.for_component("messaging"), self.identity, audit=self.audit)
        self.scheduler = Scheduler(self.tasks.for_component("scheduler"), conn=conn, agents=self.agents, approvals=self.approvals,
                                   policy=self.policy, runtime=self.runtime, identity=self.identity,
                                   audit=self.audit, workflows=self.workflows)
        self.director = StudioDirectorService(conn, self.tasks.for_component("director"), self.workflows, self.workflow_registry, self.agents,
                                              self.approvals, self.identity, budget=self.budget,
                                              scheduler=self.scheduler, audit=self.audit)
        self.unity = UnityRecords(conn, self.tasks.for_component("unity"), audit=self.audit, identity=self.identity, fs=self.fs,
                                  policy=self.policy)
        self.backups = BackupService(conn, self.settings.db_path, self.settings.backup_dir, policy=self.policy,
                                     identity=self.identity, audit=self.audit)
        self.projects = ProjectService(conn, self.tasks.for_component("projects"), self.identity, audit=self.audit)
        self.unity_registry = UnityRegistry(conn, self.tasks.for_component("unity_registry"), self.identity, self.fs, audit=self.audit,
                                          policy=self.policy)
        self.unity_runner = UnityRunner(conn, self.unity_registry, self.identity, self.fs, self.settings,
                                        audit=self.audit, policy=self.policy, tasks=self.tasks.for_component("unity_runner"))
        self.deliverables = DeliverableService(conn, self.tasks.for_component("deliverables"), self.identity, audit=self.audit, agents=self.agents)
        self.quality = QualityService(conn, self.identity, audit=self.audit)
        self.releases = ReleaseService(conn, self.tasks.for_component("release"), self.identity, self.approvals, self.quality,
                                       policy=self.policy, audit=self.audit)
        self.recovery = RecoveryService(conn, self.tasks.for_component("recovery"), self.identity, audit=self.audit)
        self.scheduler.recovery = self.recovery
        self.executions.policy = self.policy
        self.memory.policy = self.policy
        for _svc in (self.deliverables, self.quality, self.recovery, self.projects, self.releases):
            _svc.policy = self.policy
        self.projects.access = self.access
        self.deletion = DeletionService(conn, self.tasks.for_component("deletion"), self.identity, self.policy, self.access,
                                        audit=self.audit, backups=self.backups)
        self.provider_activation = ProviderActivation(self.providers, self.settings, self.approvals, self.budget,
                                                      self.identity, policy=self.policy, audit=self.audit,
                                                      tasks=self.tasks.for_component("providers"))
        for _name in ("anthropic", "openai"):          # external clients fail closed without this per-call gate
            self.providers.get(_name).gate = self.provider_activation
        self.recovery.executions, self.recovery.unity_runner = self.executions, self.unity_runner
        self.director.policy = self.policy
        self.messaging.access = self.access
        self.director.providers = self.providers
        self.insights = StudioInsights(self)
        self.security = SecurityInsights(self)
        for _name in ("memory", "deliverables", "quality", "releases", "recovery"):
            setattr(self.director, _name, getattr(self, _name))
        self.reports = ReportManager(conn, self.tasks.for_component("reports"), self.budget, self.approvals, self.agents,
                                     self.audit, self.workflows, self.executions, self.scheduler, self.memory)
        self.reports.policy = self.policy

    # ----------------------------------------------------------- construction
    @classmethod
    def from_settings(cls, settings: Optional[Settings] = None) -> "StudioOrchestrator":
        s = settings or load_settings()
        o = cls(init_db(s.db_path), s)
        o.bootstrap()
        o.recover_after_restart()
        return o

    def bootstrap(self) -> None:
        """Load agent definitions and workflow definitions (idempotent)."""
        if self.settings.agents_dir.is_dir():
            self.agents.load_directory(self.settings.agents_dir)
        self.workflow_registry.agent_registry = self.agents
        self.workflow_registry.load_directory()
        self.workflows.register_definitions(self.identity.issue_system("workflow"))

    def recover_after_restart(self) -> dict:
        """Idempotent start-up recovery: free agents stuck BUSY, re-sync persisted workflow runs, and report what a
        human must look at. Nothing is re-executed automatically."""
        report = {"runtime": self.runtime.recover_after_restart(), "workflows": self.workflows.recover_after_restart(),
                  "unity_runs": self.unity_runner.recover_interrupted()}
        log.info("recovery completed", extra={"fields": {k: len(v) for k, v in report["runtime"].items()}})
        return report

    # ------------------------------------------------------------- operations
    def set_log_level(self, level: str, actor) -> str:
        actor = self.policy.authorize_studio("settings.log_level", actor)   # configuration needs a verified human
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

    def unity_validate(self, raw_path: str, principal):
        """Validate a Unity project folder; the path must be inside the allowed Unity roots (policy-checked)."""
        from ..integrations.unity import validate_project
        return validate_project(self.policy.resolve_path(principal, "unity", raw_path, must_be="dir"))

    def unity_inspect(self, raw_path: str, principal) -> dict:
        from ..integrations.unity import inspect_source_structure
        return inspect_source_structure(self.policy.resolve_path(principal, "unity", raw_path, must_be="dir"))

    def reads(self, principal):
        """Principal-bound reads of project data (deliverables, releases, quality, Unity records); see scoped_reads.py."""
        from .scoped_reads import ScopedReads
        return ScopedReads(self, principal)

    def seed_demo(self, actor: Principal) -> Project:
        """Create a clearly-labelled demo project with a planning-only workflow. Idempotent.
        Requires a verified human operator."""
        actor = self.policy.authorize_studio("settings.demo_data", actor)
        for p in self.tasks.list_projects():
            if p.name == DEMO_PROJECT_NAME:
                return p
        project = self.tasks.create_project(
            DEMO_PROJECT_NAME, "Demo data. Tasks are planned only; no work has been executed.",
            is_demo=True, actor=actor)
        self.access.bootstrap(project.id, actor)           # members-only: demo tasks are never readable by signed-out visitors
        run = self.workflows.initialize("RPG_GAME_PRODUCTION", project.id, actor, mode="planning_only")
        self.workflows.start(run.id, actor)
        return project

    def close(self) -> None:
        self.conn.close()
