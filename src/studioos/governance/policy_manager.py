"""Central policy: ONE place that decides whether a sensitive action is allowed.

`evaluate(domain, action, ...)` returns a `PolicyDecision`; `enforce(...)` raises `PermissionDenied` on denial and
audits the outcome. **Default deny**: an unconfigured (domain, action) pair is refused. Rules are explicit methods
below so each is readable and testable.

Domains: agent, project, data, task, spending, budget, provider, filesystem, git, unity, publishing, external.
Rules that gate features which do not exist yet (publishing, external API / data transfer / communication) deny
unconditionally and say so - an approval alone never enables a feature that has no implementation.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from ..core.exceptions import (ApprovalRequired, AuthenticationError, NotFoundError, PermissionDenied,
                               StudioOSError)
from ..core.identity import Permission, Principal, PrincipalType
from ..core.models import ActionCategory, AgentState, ProviderStatus

PROTECTED_BRANCHES = frozenset({"main", "master", "production"})

POLICY_TABLE = {
    ActionCategory.PURCHASE: "Buying assets, licenses, tools or services",
    ActionCategory.PAID_SUBSCRIPTION: "Starting or renewing a paid subscription or metered API usage",
    ActionCategory.EXTERNAL_PUBLISH: "Publishing anything outside the studio (store page, social, press)",
    ActionCategory.DESTRUCTIVE_OP: "Deleting or irreversibly changing data or files",
    ActionCategory.PRODUCTION_RELEASE: "Shipping a production release",
    ActionCategory.PROTECTED_GIT_OPERATION: "Changing a protected Git branch",
    ActionCategory.BUDGET_CHANGE: "Revising an approved project budget",
    ActionCategory.EXTERNAL_API_ACTIVATION: "Activating an external AI/API provider",
    ActionCategory.EXTERNAL_DATA_TRANSFER: "Sending project data to an external service",
    ActionCategory.EXTERNAL_COMMUNICATION: "Sending communications outside the studio",
}

_GIT_READ_ONLY = frozenset({"status", "log", "diff", "show", "rev-parse", "ls-files", "describe",
                            "blame", "shortlog", "ls-remote", "remote", "config", "fetch"})
_GIT_MUTATING = frozenset({"commit", "merge", "rebase", "reset", "push", "tag", "cherry-pick",
                           "revert", "pull", "checkout", "switch", "am", "apply", "stash"})
_GIT_DESTRUCTIVE_FLAGS = {"--force", "-f", "--force-with-lease", "--hard", "-D", "--delete", "-d"}
AUDITED_WHEN_ALLOWED = {"spending", "budget", "provider", "publishing", "external", "git", "unity", "release",
                        "production", "filesystem", "project", "data"}
# Project capability each policy rule needs on top of its own checks (see governance/project_access.py).
PROJECT_CAPS = {
    ("agent", "execute_task"): "execute", ("project", "modify"): "operate", ("spending", "record"): "operate",
    ("spending", "reserve"): "operate", ("budget", "change"): "review", ("unity", "record_build"): "operate",
    ("unity", "register"): "operate", ("unity", "inspect"): "operate", ("unity", "asset_update"): "contribute",
    ("unity", "execute"): "execute", ("release", "prepare"): "operate", ("release", "mark_candidate"): "operate",
    ("data", "read_memory"): "view",
}
MUTATING_CAPS = {"contribute", "operate", "execute"}


@dataclass(frozen=True)
class ActionSpec:
    """A project-scoped action: the project capability it needs, the global permission a HUMAN must also hold, and whether the
    decision is recorded even when allowed (sensitive actions)."""
    capability: str
    human_perm: Optional[Permission] = Permission.OPERATE
    audit_allowed: bool = False
    description: str = ""
    agents: bool = True          # False: an AGENT principal is refused whatever the project mode (agents never do this)


# The single table of project-scoped service actions. Default deny: a key that is not here is refused and audited.
# Services call `PolicyManager.authorize(key, actor, project_id, ...)`; docs/GOVERNANCE.md and a test list every key.
PROJECT_ACTIONS: dict[str, ActionSpec] = {
    "task.read": ActionSpec("view", None, description="read a task, its history, comments, deliverables, readiness"),
    "task.create": ActionSpec("contribute", description="create a task"),
    "task.update": ActionSpec("contribute", description="edit task fields, priority, result"),
    "task.submit": ActionSpec("contribute", description="submit a draft task"),
    "task.comment": ActionSpec("contribute", description="add a comment"),
    "task.deliverable": ActionSpec("contribute", description="attach a deliverable reference"),
    "task.assign": ActionSpec("operate", description="assign or reassign a task"),
    "task.transition": ActionSpec("operate", description="change task status (not a review outcome)"),
    "task.dependency": ActionSpec("operate", description="add or remove a task dependency"),
    "task.refresh": ActionSpec("operate", description="auto-block / promote tasks of a project"),
    "task.archive": ActionSpec("operate", audit_allowed=True, description="archive a finished task", agents=False),
    "task.delete": ActionSpec("operate", audit_allowed=True, description="delete a draft task (also needs an approval)", agents=False),
    "task.review": ActionSpec("review", Permission.REVIEW_TASKS, True, "decide a review (completed / revision required)", agents=False),
    "task.set_gate": ActionSpec("admin", Permission.CHANGE_GOVERNANCE, True, "change a task's approval requirement", agents=False),
    "task.remove": ActionSpec("operate", audit_allowed=True, description="delete a task (purge or tombstone; confirmation and reason required)",
                              agents=False),
    "project.delete": ActionSpec("admin", Permission.OPERATE, True,
                                 "delete a project (purge or tombstone; typed name and reason required; legacy open projects also need the studio owner)",
                                 agents=False),
    "release.remove_plan": ActionSpec("operate", audit_allowed=True, description="delete a draft or rejected release plan", agents=False),
    "milestone.remove": ActionSpec("operate", audit_allowed=True, description="delete a project milestone", agents=False),
    "workflow.create": ActionSpec("operate", description="initialize a workflow run", agents=False),
    "workflow.execute": ActionSpec("execute", description="start/pause/resume/cancel/recover a run, begin/fail/retry a stage", agents=False),
    "workflow.mode": ActionSpec("execute", audit_allowed=True, description="change a run's execution mode", agents=False),
    "workflow.outcome": ActionSpec("review", Permission.REVIEW_TASKS, True,
                                   "record the outcome of a completed workflow stage (decides skip / rework)", agents=False),
    "director.plan": ActionSpec("contribute", Permission.OPERATE, True, "store a Studio Director plan (rule-based or AI-assisted proposal)",
                                agents=False),
    "director.decide_plan": ActionSpec("review", Permission.APPROVE_REQUESTS, True, "approve or reject a stored director plan", agents=False),
    "director.instantiate": ActionSpec("operate", Permission.OPERATE, True, "create the workflow run from an APPROVED plan", agents=False),
    "memory.read": ActionSpec("view", None, description="read project memory"),
    "memory.write": ActionSpec("contribute", description="create or edit project memory"),
    "memory.review": ActionSpec("review", Permission.OPERATE, True, "accept an unverified memory entry as reviewed", agents=False),
    "memory.verify": ActionSpec("review", Permission.VERIFY_MEMORY, True, "review/verify/supersede project memory, resolve conflicts", agents=False),
    "approval.decide": ActionSpec("review", Permission.APPROVE_REQUESTS, True, "decide or revoke an approval tied to a project", agents=False),
    "execution.attest": ActionSpec("review", Permission.ATTEST_AI, True, "attest that a human-run AI produced an output", agents=False),
    "execution.verify": ActionSpec("review", Permission.VERIFY_RESULTS, True, "verify an execution result", agents=False),
    "approval.request": ActionSpec("contribute", None, False, "request an approval for a project"),
}


@dataclass(frozen=True)
class StudioActionSpec:
    """A studio-level (not project-scoped) action. `system_components` lists the named system principals (`system:<name>`) that
    may perform it: None = no system principal, ("*",) = any verified system principal. Agents never unless `agents`."""
    human_perm: Optional[Permission]
    system_components: Optional[tuple] = None
    agents: bool = False
    audit_allowed: bool = True
    description: str = ""


# Default deny: a key that is not here is refused and audited. Services call `PolicyManager.authorize_studio(key, actor)`.
STUDIO_ACTIONS: dict[str, StudioActionSpec] = {
    "operator.create": StudioActionSpec(Permission.MANAGE_OPERATORS, description="create an operator (after bootstrap)"),
    "operator.deactivate": StudioActionSpec(Permission.MANAGE_OPERATORS, description="disable an operator and end their sessions"),
    "operator.reactivate": StudioActionSpec(Permission.MANAGE_OPERATORS, description="re-enable an operator"),
    "operator.set_role": StudioActionSpec(Permission.MANAGE_OPERATORS, description="change an operator's global role"),
    "operator.revoke_sessions": StudioActionSpec(Permission.MANAGE_OPERATORS, description="end all sessions of an operator"),
    "operator.inspect": StudioActionSpec(Permission.MANAGE_OPERATORS, description="inspect another operator's permissions"),
    "operator.sessions": StudioActionSpec(Permission.MANAGE_OPERATORS, description="list other operators' active sessions"),
    "agent.lifecycle.restore": StudioActionSpec(Permission.OPERATE, ("registry",), description="restore an agent's capability (ready/enable)"),
    "agent.lifecycle.runtime_move": StudioActionSpec(Permission.OPERATE, ("*",), audit_allowed=False,
                                                     description="runtime bookkeeping moves (ready<->busy, error)"),
    "audit.verify": StudioActionSpec(Permission.MANAGE_OPERATORS, ("*",), audit_allowed=False,
                                     description="run a full audit-integrity verification on demand"),
    "audit.checkpoint": StudioActionSpec(Permission.MANAGE_OPERATORS, ("audit", "backup"), description="create an audit checkpoint"),
    "audit.export": StudioActionSpec(Permission.MANAGE_OPERATORS, description="export an audit anchor to keep outside the database"),
    "backup.create": StudioActionSpec(Permission.OPERATE, ("backup",), description="create an encrypted, verified database backup"),
    "backup.verify": StudioActionSpec(Permission.OPERATE, description="decrypt and verify a backup (read-only)"),
    "backup.list": StudioActionSpec(Permission.OPERATE, description="list backups (metadata only)"),
    "backup.restore": StudioActionSpec(Permission.CHANGE_GOVERNANCE, description="restore a backup to a new file or replace the live database"),
    "backup.retention": StudioActionSpec(Permission.CHANGE_GOVERNANCE, description="remove old backups beyond the retention count"),
    "settings.log_level": StudioActionSpec(Permission.OPERATE, description="change the log level"),
    "settings.demo_data": StudioActionSpec(Permission.OPERATE, description="load the labelled demo project"),
    "workspace.reset": StudioActionSpec(Permission.CHANGE_GOVERNANCE, description="owner-only workspace reset (verified backup first; "
                                                                                  "users, sessions, settings, schema and audit are preserved)"),
    "workflow.register_definitions": StudioActionSpec(Permission.CHANGE_GOVERNANCE, ("workflow",),
                                                      description="persist workflow definitions (immutable versions)"),
}


def studio_actions_markdown() -> str:
    lines = ["| Action key | Humans (global permission) | System components | Agents | Audited when allowed | Purpose |",
             "|---|---|---|---|---|---|"]
    for key, s in STUDIO_ACTIONS.items():
        comps = "-" if s.system_components is None else ("any" if s.system_components == ("*",) else ", ".join(s.system_components))
        lines.append(f"| `{key}` | {s.human_perm.value if s.human_perm else '-'} | {comps} | {'may' if s.agents else 'never'} | "
                     f"{'yes' if s.audit_allowed else 'no'} | {s.description} |")
    return chr(10).join(lines)


def project_actions_markdown() -> str:
    """Markdown table of PROJECT_ACTIONS (embedded in docs/PROJECT_PERMISSION_MATRIX.md; a test fails if the document drifts)."""
    lines = ["| Action key | Project capability | Global permission (humans) | Agents | Audited when allowed | Purpose |",
             "|---|---|---|---|---|---|"]
    for key, s in PROJECT_ACTIONS.items():
        lines.append(f"| `{key}` | {s.capability} | {s.human_perm.value if s.human_perm else '-'} | "
                     f"{'may (own task)' if s.agents else 'never'} | {'yes' if s.audit_allowed else 'no'} | {s.description} |")
    return chr(10).join(lines)


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str
    rule: str
    requires_approval: Optional[ActionCategory] = None


def allow(rule: str, reason: str = "allowed") -> PolicyDecision:
    return PolicyDecision(True, reason, rule)


def deny(rule: str, reason: str, requires: Optional[ActionCategory] = None) -> PolicyDecision:
    return PolicyDecision(False, reason, rule, requires)


class PolicyManager:
    def __init__(self, approvals, audit=None, identity=None, agents=None, tasks=None, settings=None, fs=None):
        self.approvals, self.audit, self.identity = approvals, audit, identity
        self.agents, self.tasks, self.settings, self.fs = agents, tasks, settings, fs
        self.access = None            # ProjectAccess, injected by the orchestrator
        self._rules = {
            ("agent", "execute_task"): self._agent_execute_task,
            ("project", "modify"): self._project_modify,
            ("data", "read_memory"): self._data_read_memory,
            ("task", "schedule"): self._task_schedule,
            ("spending", "record"): self._spending,
            ("spending", "reserve"): self._spending,
            ("budget", "change"): self._budget_change,
            ("provider", "use"): self._provider_use,
            ("filesystem", "read"): self._filesystem,
            ("git", "operate"): self._git_operate,
            ("unity", "record_build"): self._unity_record_build,
            ("unity", "execute"): self._unity_execute,
            ("unity", "register"): self._unity_human_op,
            ("unity", "inspect"): self._unity_human_op,
            ("unity", "asset_update"): self._unity_asset_update,
            ("release", "prepare"): self._release_prepare,
            ("release", "mark_candidate"): self._release_prepare,
            ("production", "contribute"): self._production("contribute"),
            ("production", "operate"): self._production("operate"),
            ("production", "review"): self._production("review"),
            ("production", "execute"): self._production("execute"),
            ("production", "admin"): self._production("admin"),
            ("publishing", "publish"): self._publishing,
            ("external", "activate_api"): self._external_not_implemented(ActionCategory.EXTERNAL_API_ACTIVATION),
            ("external", "transfer_data"): self._external_not_implemented(ActionCategory.EXTERNAL_DATA_TRANSFER),
            ("external", "communicate"): self._external_not_implemented(ActionCategory.EXTERNAL_COMMUNICATION),
        }

    # ------------------------------------------------------------ evaluation
    def evaluate(self, domain: str, action: str, *, principal: Any = None, project_id: Optional[int] = None,
                 resource: str = "", attrs: Optional[dict] = None) -> PolicyDecision:
        rule = self._rules.get((domain, action))
        if rule is None:
            return deny("default_deny", f"no policy is configured for {domain}.{action}: denied by default")
        try:
            decision = rule(principal, project_id, resource, attrs or {})
        except (AuthenticationError, PermissionDenied) as e:
            return deny(f"{domain}.{action}", str(e))
        except NotFoundError as e:
            return deny(f"{domain}.{action}", f"unknown resource: {e}")
        cap = PROJECT_CAPS.get((domain, action))          # the rule's own checks come first, then project membership
        if decision.allowed and cap and project_id is not None and self.access is not None and principal is not None:
            why = self.access.check(principal, project_id, cap)
            if why is not None:
                return deny(f"{domain}.{action}", why)
        return decision

    def enforce(self, domain: str, action: str, **kw) -> PolicyDecision:
        d = self.evaluate(domain, action, **kw)
        if self.audit and (not d.allowed or domain in AUDITED_WHEN_ALLOWED):
            self.audit.log(kw.get("principal") if isinstance(kw.get("principal"), (str, Principal)) else "unknown",
                           f"policy.{domain}.{action}", "policy", kw.get("resource", ""), category="security",
                           details={"rule": d.rule, "reason": d.reason,
                                    "requires_approval": d.requires_approval.value if d.requires_approval else None},
                           project_id=kw.get("project_id"), result="success" if d.allowed else "denied")
        if not d.allowed:
            if d.requires_approval is not None:        # a missing approval is reported as such, not as a bare denial
                raise ApprovalRequired(f"policy denied {domain}.{action}: {d.reason}")
            raise PermissionDenied(f"policy denied {domain}.{action}: {d.reason}")
        return d

    def authorize(self, key: str, actor: Any, project_id: int, *, task: Any = None, resource: str = "") -> Optional[Principal]:
        """Central decision for a project-scoped service action (see PROJECT_ACTIONS). Default deny for unknown keys.
        Uses the shared `ProjectAccess.authorize` engine, audits every denial (`policy.<key>`) and every allowed sensitive action.
        Returns the verified principal (None for a plain-string actor in a legacy `open` project)."""
        spec = PROJECT_ACTIONS.get(key)
        who = actor if isinstance(actor, (str, Principal)) else "unknown"
        if spec is None or self.access is None:
            why = (f"no policy is configured for {key}: denied by default" if spec is None
                   else "project access control is not configured")
            self._record(key, who, project_id, resource, "denied", "default_deny", why)
            raise PermissionDenied(f"policy denied {key}: {why}")
        try:
            verified = self.access.authorize(actor, project_id, spec.capability, task=task, human_perm=spec.human_perm)
        except (PermissionDenied, AuthenticationError) as e:
            self._record(key, who, project_id, resource, "denied", key, str(e))
            raise
        if verified is not None and verified.type is PrincipalType.AGENT and not spec.agents:
            why = f"agents cannot perform {key}"
            self._record(key, who, project_id, resource, "denied", key, why)
            raise PermissionDenied(f"policy denied {key}: {why}")
        if spec.audit_allowed:
            self._record(key, who, project_id, resource, "success", key, "allowed")
        return verified

    def authorize_studio(self, key: str, actor: Any, *, resource: str = "") -> Principal:
        """Central decision for a studio-level action (see STUDIO_ACTIONS). Default deny for unknown keys; the actor must be a
        verified principal (a name string is never enough). Humans need the global permission, system principals must be an
        allowed named component, agents are refused unless the action says otherwise. Denials and (by default) allows are audited."""
        spec = STUDIO_ACTIONS.get(key)
        who = actor if isinstance(actor, (str, Principal)) else "unknown"
        if spec is None:
            self._record(key, who, None, resource, "denied", "default_deny", "no policy is configured: denied by default")
            raise PermissionDenied(f"policy denied {key}: no policy is configured: denied by default")
        try:
            p = self.identity.verify(actor)
            if p.type is PrincipalType.HUMAN:
                if spec.human_perm is not None:
                    self.identity.require_human(p, spec.human_perm)
            elif p.type is PrincipalType.AGENT:
                if not spec.agents:
                    raise PermissionDenied(f"policy denied {key}: agents cannot perform this action")
            else:
                component = p.id.split(":", 1)[-1]
                allowed = spec.system_components
                if allowed is None or ("*" not in allowed and component not in allowed):
                    raise PermissionDenied(f"policy denied {key}: system principal '{p.id}' is not an allowed component")
        except (PermissionDenied, AuthenticationError) as e:
            self._record(key, who, None, resource, "denied", key, str(e))
            raise
        if spec.audit_allowed:
            self._record(key, p, None, resource, "success", key, "allowed")
        return p

    def _record(self, key: str, who, project_id, resource: str, result: str, rule: str, reason: str) -> None:
        if self.audit:
            self.audit.log(who, f"policy.{key}", "policy", resource, category="security", project_id=project_id,
                           result=result, details={"rule": rule, "reason": reason[:300]})

    # ----------------------------------------------------------------- helpers
    def _human(self, principal, permission: Permission) -> Principal:
        return self.identity.require_human(principal, permission)

    def _project_active(self, project_id) -> Optional[str]:
        if project_id is None or self.tasks is None:
            return None
        project = self.tasks.get_project(project_id)
        return None if project.status == "active" else f"project {project_id} is {project.status}"

    # ------------------------------------------------------------------- rules
    def _agent_execute_task(self, principal, project_id, resource, attrs) -> PolicyDecision:
        """Only a verified human operator or the trusted runtime/scheduler may trigger execution - never an agent."""
        p = self.identity.verify(principal)
        if p.type is PrincipalType.AGENT:
            return deny("agent.execute_task", "agents cannot trigger task execution (including their own)")
        if p.type is PrincipalType.HUMAN:
            self._human(p, Permission.OPERATE)
        if (why := self._project_active(project_id)):
            return deny("agent.execute_task", why)
        agent_id = attrs.get("agent_id")
        if agent_id and self.agents is not None:
            rec = self.agents.get_record(agent_id)
            if rec.lifecycle_state != AgentState.READY:
                return deny("agent.execute_task", f"agent '{agent_id}' is {rec.lifecycle_state.value}")
        return allow("agent.execute_task")

    def _project_modify(self, principal, project_id, resource, attrs) -> PolicyDecision:
        self._human(principal, Permission.OPERATE)
        if attrs.get("status_change"):
            return allow("project.modify", "status changes are allowed whatever the current status")
        why = self._project_active(project_id)
        return deny("project.modify", why) if why else allow("project.modify")

    def _data_read_memory(self, principal, project_id, resource, attrs) -> PolicyDecision:
        scope, owner_project = attrs.get("scope"), attrs.get("memory_project_id")
        if scope == "studio":
            return allow("data.read_memory", "studio memory is shared")
        if scope == "project":
            if owner_project is not None and owner_project == project_id:
                return allow("data.read_memory")
            return deny("data.read_memory", "project memory is private to its project (no cross-project access)")
        if scope == "agent":
            return allow("data.read_memory") if attrs.get("memory_agent_id") == attrs.get("agent_id") \
                else deny("data.read_memory", "agent memory is private to that agent")
        return deny("data.read_memory", "unknown memory scope")

    def _task_schedule(self, principal, project_id, resource, attrs) -> PolicyDecision:
        """Eligibility to be scheduled for execution. attrs: task (Task), valid_gate (bool)."""
        task = attrs["task"]
        if (why := self._project_active(task.project_id)):
            return deny("task.schedule", why)
        if not task.assignee_agent_id:
            return deny("task.schedule", "task has no assigned agent")
        rec = self.agents.get_record(task.assignee_agent_id)
        if rec.lifecycle_state != AgentState.READY:
            return deny("task.schedule", f"agent '{rec.id}' is {rec.lifecycle_state.value}")
        if task.approval_category is not None and not attrs.get("valid_gate"):
            return deny("task.schedule", f"requires an approved '{task.approval_category.value}' approval",
                        task.approval_category)
        return allow("task.schedule")

    def _spending(self, principal, project_id, resource, attrs) -> PolicyDecision:
        self._human(principal, Permission.RECORD_EXPENDITURE)
        if (why := self._project_active(project_id)):
            return deny("spending", why)
        return allow("spending")

    def _budget_change(self, principal, project_id, resource, attrs) -> PolicyDecision:
        self._human(principal, Permission.APPROVE_BUDGET)
        if attrs.get("revision") and not attrs.get("approval_id"):
            return deny("budget.change", "revising an approved budget needs an approved budget_change",
                        ActionCategory.BUDGET_CHANGE)
        return allow("budget.change")

    def _provider_use(self, principal, project_id, resource, attrs) -> PolicyDecision:
        status = attrs.get("status")
        if status != ProviderStatus.AVAILABLE:
            return deny("provider.use", f"provider '{resource}' is {getattr(status, 'value', status)}")
        if attrs.get("external"):
            if project_id is not None and not self._provider_granted(project_id, resource):
                return deny("provider.use", f"external provider '{resource}' is not permitted for this project: "
                                            "a project admin must grant it first")
            if project_id is None or not self._provider_activated(project_id, resource):
                return deny("provider.use", "external providers need an approved external_api_activation",
                            ActionCategory.EXTERNAL_API_ACTIVATION)
            return allow("provider.use")             # the per-call gate still checks budget, calls left and expiry
        return allow("provider.use")

    def _provider_activated(self, project_id: int, provider: str) -> bool:
        """An owner-approved, unexpired, unrevoked activation with calls left exists for this project and provider."""
        if self.access is None:
            return False
        from ..core.database import utcnow_iso
        return self.access.conn.execute(
            "SELECT 1 FROM provider_activations WHERE project_id=? AND provider=? AND revoked_at IS NULL AND expires_at>? "
            "AND calls_used<max_calls", (project_id, provider, utcnow_iso())).fetchone() is not None

    def _provider_granted(self, project_id: int, provider: str) -> bool:
        if self.access is None:
            return False
        return self.access.conn.execute(
            "SELECT 1 FROM project_provider_permissions WHERE project_id=? AND provider=? AND revoked_at IS NULL",
            (project_id, provider)).fetchone() is not None

    def _production(self, cap: str):
        """Project capability gate for production services (deliverables, gates, recovery, projects, scheduler)."""
        def rule(principal, project_id, resource, attrs) -> PolicyDecision:
            if project_id is None:
                return deny(f"production.{cap}", "a project is required")
            if self.access is None:
                return deny(f"production.{cap}", "project access control is not configured")
            why = self.access.check(principal, project_id, cap)
            if why is not None:
                return deny(f"production.{cap}", why)
            if cap in MUTATING_CAPS and (why := self._project_active(project_id)):
                return deny(f"production.{cap}", why)
            return allow(f"production.{cap}")
        return rule

    def resolve_path(self, principal, kind: str, raw, *, project_id: Optional[int] = None, must_be: str = "file",
                     suffixes=None, max_bytes=None, non_empty: bool = False):
        """The single door for user-supplied paths: policy decision (audited) first, then FileAccessPolicy resolution.
        Needs a verified principal; the returned path is already confined to the approved roots."""
        self.identity.verify(principal)
        self.enforce("filesystem", "read", principal=principal, project_id=project_id, resource=str(raw),
                     attrs={"kind": kind, "must_be": must_be, "suffixes": suffixes, "max_bytes": max_bytes})
        return self.fs.resolve(kind, raw, must_be=must_be, suffixes=suffixes, max_bytes=max_bytes, non_empty=non_empty)

    def _filesystem(self, principal, project_id, resource, attrs) -> PolicyDecision:
        if self.fs is None:
            return deny("filesystem.read", "no filesystem policy configured")
        p = self.identity.verify(principal)
        if p.type is PrincipalType.AGENT:
            return deny("filesystem.read", "agents cannot read user-supplied paths")
        if p.type is PrincipalType.HUMAN:
            self._human(p, Permission.OPERATE)
        try:
            self.fs.resolve(attrs.get("kind", ""), resource, must_be=attrs.get("must_be", "file"),
                            suffixes=attrs.get("suffixes"), max_bytes=attrs.get("max_bytes"))
        except StudioOSError as e:                  # any refusal by the path policy is a denial with its reason
            return deny("filesystem.read", str(e))
        return allow("filesystem.read")

    def _git_operate(self, principal, project_id, resource, attrs) -> PolicyDecision:
        p = self.identity.verify(principal)
        if p.type is PrincipalType.AGENT:
            return deny("git.operate", "agents cannot run git commands")
        if p.type is PrincipalType.HUMAN:
            self._human(p, Permission.OPERATE)
        needed = self.required_for_git(list(attrs.get("args", [])), attrs.get("branch", ""))
        if needed:
            first = sorted(needed, key=lambda c: c.value)[0]
            return deny("git.operate", f"needs approval: {', '.join(sorted(c.value for c in needed))}", first)
        return allow("git.operate")

    def _unity_record_build(self, principal, project_id, resource, attrs) -> PolicyDecision:
        self._human(principal, Permission.OPERATE)
        return allow("unity.record_build")

    def _unity_human_op(self, principal, project_id, resource, attrs) -> PolicyDecision:
        self._human(principal, Permission.OPERATE)
        if (why := self._project_active(project_id)):
            return deny("unity.register", why)
        return allow("unity.human_op")

    def _unity_asset_update(self, principal, project_id, resource, attrs) -> PolicyDecision:
        """Any verified principal may move asset work along; review states are checked by the service (human only)."""
        p = self.identity.verify(principal)
        if p.type is PrincipalType.HUMAN:
            self._human(p, Permission.OPERATE)
        if (why := self._project_active(project_id)):
            return deny("unity.asset_update", why)
        return allow("unity.asset_update")

    def _unity_execute(self, principal, project_id, resource, attrs) -> PolicyDecision:
        """Batch-mode Unity: verified human, execution switched on, project not planning-only."""
        self._human(principal, Permission.OPERATE)
        if self.settings is None or not getattr(self.settings, "unity_execution_enabled", False):
            return deny("unity.execute", "Unity execution is disabled (STUDIOOS_UNITY_EXECUTION_ENABLED)")
        if (why := self._project_active(project_id)):
            return deny("unity.execute", why)
        mode = self.tasks.get_project(project_id).execution_mode if self.tasks and project_id else "planning_only"
        if mode == "planning_only":
            return deny("unity.execute", "project is in planning_only mode: no external execution")
        return allow("unity.execute")

    def _release_prepare(self, principal, project_id, resource, attrs) -> PolicyDecision:
        self._human(principal, Permission.OPERATE)
        if (why := self._project_active(project_id)):
            return deny("release.prepare", why)
        return allow("release.prepare", "preparing a release is local record-keeping; publishing stays disabled")

    def _publishing(self, principal, project_id, resource, attrs) -> PolicyDecision:
        return deny("publishing.publish", "publishing is not implemented; it would require approved external_publish "
                    "and production_release approvals", ActionCategory.EXTERNAL_PUBLISH)

    @staticmethod
    def _external_not_implemented(category: ActionCategory):
        def rule(principal, project_id, resource, attrs) -> PolicyDecision:
            return deny(f"external.{category.value}", f"no implementation exists; {category.value} needs an approved "
                        "approval and is refused until one is built", category)
        return rule

    # ---------------------------------------------------------- git + approvals
    @staticmethod
    def is_protected_branch(branch: str) -> bool:
        b = (branch or "").strip().lower()
        return b in PROTECTED_BRANCHES or b.startswith("release/") or b.startswith("release-")

    def gate(self, category: ActionCategory, approval_id: Optional[int]):
        """Raise ApprovalRequired unless a valid human approval for `category` is supplied."""
        return self.approvals.consume(approval_id, category)

    def required_for_git(self, args: list[str], current_branch: str) -> set[ActionCategory]:
        """Categories of human approval needed for a git invocation (unknown commands: deny by default)."""
        if not args:
            return {ActionCategory.DESTRUCTIVE_OP}
        sub, rest = args[0], args[1:]
        needed: set[ActionCategory] = set()
        flags = {a for a in rest if a.startswith("-")}
        if sub == "branch":
            if flags & {"-D", "-d", "--delete", "-m", "-M"}:
                needed.add(ActionCategory.DESTRUCTIVE_OP)
            return needed
        if sub in _GIT_READ_ONLY:
            if sub == "config" and flags & {"--global", "--system", "--unset", "--add"}:
                needed.add(ActionCategory.DESTRUCTIVE_OP)
            return needed
        if sub not in _GIT_MUTATING and sub not in {"clean", "rm", "gc", "prune", "filter-branch"}:
            return {ActionCategory.DESTRUCTIVE_OP}
        if sub in {"clean", "rm", "gc", "prune", "filter-branch"} or flags & _GIT_DESTRUCTIVE_FLAGS:
            needed.add(ActionCategory.DESTRUCTIVE_OP)
        targets = {t.split(":")[-1].strip().lower() for t in rest if not t.startswith("-")}
        if self.is_protected_branch(current_branch) or any(self.is_protected_branch(t) for t in targets):
            if sub != "stash":
                needed.add(ActionCategory.PROTECTED_GIT_OPERATION)
        return needed

    def check_git(self, args: list[str], current_branch: str,
                  approval_ids: Optional[dict[ActionCategory, int]] = None) -> None:
        """Consume the approvals a git operation needs; raises ApprovalRequired if any is missing."""
        approval_ids = approval_ids or {}
        for cat in sorted(self.required_for_git(args, current_branch), key=lambda c: c.value):
            self.approvals.consume(approval_ids.get(cat), cat)
