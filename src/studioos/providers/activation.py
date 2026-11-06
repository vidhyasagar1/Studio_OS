"""Readiness and activation gate for an external AI provider. **No external client exists, so activation can never
succeed today**; this module only implements the safe interface around it:

  readiness()          read-only checklist (credentials present? flag set? client implemented? approvals? budget?
                       data-transfer approval? timeout? isolation?). Never prints or returns a secret.
  request_activation() files two PENDING critical approvals (external_api_activation + external_data_transfer) for a
                       project; a verified human with approve_requests must decide them.
  activate()           re-checks everything and REFUSES while no client is implemented, WITHOUT consuming approvals.
  record_usage()       records provider usage (tokens/calls) as non-money usage rows; cost still needs the budget path.

Nothing here makes a network call, reads Claude Code credentials, or enables a provider."""
from __future__ import annotations

import sqlite3
from typing import Optional

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import ConflictError, NotFoundError, PermissionDenied, ValidationFailed
from ..core.identity import Permission, PrincipalType
from ..core.models import ActionCategory, ApprovalStatus

CLIENT_IMPLEMENTED = {"external_api": False, "local_model": False}      # flip only when a reviewed client exists


class ProviderActivation:
    def __init__(self, providers, settings, approvals, budget, identity, policy=None, audit=None):
        self.providers, self.settings, self.approvals, self.budget = providers, settings, approvals, budget
        self.identity, self.policy, self.audit = identity, policy, audit

    # ----------------------------------------------------------------- checks
    def readiness(self, provider_name: str, project_id: Optional[int] = None,
                  activation_approval_id: Optional[int] = None, transfer_approval_id: Optional[int] = None) -> dict:
        prov = self.providers.get(provider_name)
        checks: list[dict] = []

        def add(name: str, ok: bool, detail: str) -> None:
            checks.append({"check": name, "ok": bool(ok), "detail": detail})

        add("provider is external", bool(getattr(prov, "external", False)) or provider_name == "local_model",
            "only providers that leave the machine (or are not yet implemented) use this gate")
        add("explicitly enabled in configuration", bool(self.settings.external_api_enabled),
            "STUDIOOS_EXTERNAL_API_ENABLED (default false)")
        add("credentials configured", self.settings.anthropic_api_key is not None,
            "set" if self.settings.anthropic_api_key is not None else "not set (the value is never shown)")
        add("client implemented", CLIENT_IMPLEMENTED.get(provider_name, False),
            "no reviewed client exists in StudioOS" if not CLIENT_IMPLEMENTED.get(provider_name, False) else "yes")
        add("execution timeout bounded", 0 < self.settings.execution_timeout_seconds <= 3600,
            f"{self.settings.execution_timeout_seconds:g}s")
        add("process isolation available", True, "deterministic process-isolated handlers exist; a real client must use them")
        if project_id is not None:
            granted = self.project_permitted(provider_name, project_id) if getattr(prov, "external", False) or \
                provider_name == "local_model" else True
            add("project-level provider permission", granted,
                "granted by a project admin" if granted else "not granted: a project admin must grant this provider to the project")
            s = self.budget.summary(project_id)
            add("project budget approved", s.approved is not None and s.approved > 0,
                f"approved={s.approved}, available={s.available}")
            add("budget headroom", (s.available or 0) > 0, f"available={s.available}")
        for label, aid, cat in (("activation approval", activation_approval_id, ActionCategory.EXTERNAL_API_ACTIVATION),
                                ("data transfer approval", transfer_approval_id, ActionCategory.EXTERNAL_DATA_TRANSFER)):
            ok = bool(aid and self.approvals.is_valid_gate(aid, cat))
            add(label, ok, "approved and unused" if ok else "missing, pending, revoked or wrong category")
        return {"provider": provider_name, "status": prov.status().value, "ready": all(c["ok"] for c in checks),
                "checks": checks}

    # ------------------------------------------------- project-level permission
    def project_permitted(self, provider_name: str, project_id: int) -> bool:
        return self.policy._provider_granted(project_id, provider_name) if self.policy is not None else False

    def project_permissions(self, project_id: int, principal) -> list[dict]:
        self.policy.authorize("task.read", principal, project_id, resource="provider-permissions")
        return [dict(r) for r in self.policy.access.conn.execute(
            "SELECT id, provider, granted_by, granted_at, reason, revoked_at, revoked_by FROM project_provider_permissions "
            "WHERE project_id=? ORDER BY id", (project_id,))]

    def grant_project_permission(self, provider_name: str, project_id: int, principal, reason: str) -> dict:
        """A project admin allows a provider for ONE project. This does not activate anything: the owner-approved activation
        gate still decides, and it refuses while no reviewed client exists."""
        p = self.identity.require_human(principal, Permission.OPERATE)
        self.policy.enforce("production", "admin", principal=p, project_id=project_id, resource=f"provider:{provider_name}")
        self.providers.get(provider_name)
        if not reason or not reason.strip():
            raise ValidationFailed("a reason is required to grant a provider to a project")
        conn = self.policy.access.conn
        with transaction(conn):
            try:
                conn.execute("INSERT INTO project_provider_permissions (project_id,provider,granted_by,granted_at,reason) "
                             "VALUES (?,?,?,?,?)", (project_id, provider_name, p.id, utcnow_iso(), reason.strip()[:500]))
            except sqlite3.IntegrityError:
                raise ConflictError(f"provider '{provider_name}' is already granted to project {project_id}") from None
            if self.audit:
                self.audit.log(p, "provider.project_granted", "project", str(project_id), category="governance",
                               project_id=project_id, details={"provider": provider_name, "reason": reason.strip()[:200]})
        return {"project_id": project_id, "provider": provider_name, "granted_by": p.id}

    def revoke_project_permission(self, provider_name: str, project_id: int, principal, reason: str) -> None:
        p = self.identity.require_human(principal, Permission.OPERATE)
        self.policy.enforce("production", "admin", principal=p, project_id=project_id, resource=f"provider:{provider_name}")
        conn = self.policy.access.conn
        with transaction(conn):
            cur = conn.execute("UPDATE project_provider_permissions SET revoked_at=?, revoked_by=? "
                               "WHERE project_id=? AND provider=? AND revoked_at IS NULL",
                               (utcnow_iso(), p.id, project_id, provider_name))
            if cur.rowcount != 1:
                raise NotFoundError(f"no active grant of '{provider_name}' for project {project_id}")
            if self.audit:
                self.audit.log(p, "provider.project_revoked", "project", str(project_id), category="governance",
                               project_id=project_id, details={"provider": provider_name, "reason": (reason or "")[:200]})

    # ---------------------------------------------------------------- actions
    def request_activation(self, provider_name: str, project_id: int, principal, justification: str) -> dict:
        p = self.identity.require_human(principal, Permission.OPERATE)
        if self.policy is not None:
            self.policy.enforce("production", "admin", principal=p, project_id=project_id)
        self.providers.get(provider_name)
        if not justification.strip():
            raise ValidationFailed("a written justification is required")
        evidence = [f"provider: {provider_name}", f"project: {project_id}", justification.strip()[:500]]
        a = self.approvals.request(ActionCategory.EXTERNAL_API_ACTIVATION, f"Activate provider {provider_name}", p,
                                   details=justification.strip(), project_id=project_id, evidence=evidence)
        b = self.approvals.request(ActionCategory.EXTERNAL_DATA_TRANSFER,
                                   f"Send project {project_id} data to provider {provider_name}", p,
                                   details=justification.strip(), project_id=project_id, evidence=evidence)
        if self.audit:
            self.audit.log(p, "provider.activation_requested", "provider", provider_name, category="governance",
                           project_id=project_id, details={"activation": a.id, "data_transfer": b.id})
        return {"activation_approval_id": a.id, "data_transfer_approval_id": b.id}

    def activate(self, provider_name: str, project_id: int, principal, activation_approval_id: int,
                 transfer_approval_id: int):
        """Refuses unless every check passes. While no client is implemented that is always, and the approvals
        are NOT consumed by a refusal."""
        p = self.identity.require_human(principal, Permission.CHANGE_GOVERNANCE)
        if self.policy is not None:
            self.policy.enforce("production", "admin", principal=p, project_id=project_id)
        r = self.readiness(provider_name, project_id, activation_approval_id, transfer_approval_id)
        if not r["ready"]:
            failed = [c["check"] for c in r["checks"] if not c["ok"]]
            if self.audit:
                self.audit.log(p, "provider.activation_refused", "provider", provider_name, category="governance",
                               project_id=project_id, result="denied", details={"failed_checks": failed})
            raise PermissionDenied("provider activation refused; unmet: " + ", ".join(failed))
        raise PermissionDenied("activation is not implemented: enabling a provider needs a reviewed client and a "
                               "code change, not just approvals")

    def record_usage(self, provider_name: str, project_id: int, principal, tokens: float = 0.0, calls: int = 0,
                     task_id: Optional[int] = None) -> list[dict]:
        """Usage rows (never money). Only trusted infrastructure (system principal) or a verified human may record."""
        p = self.identity.verify(principal)
        if p.type is PrincipalType.AGENT:
            raise PermissionDenied("agents cannot record provider usage")
        if p.type is PrincipalType.HUMAN:
            self.identity.require_human(p, Permission.RECORD_EXPENDITURE)
        rows = []
        if tokens:
            rows.append(self.budget.add_usage_record(project_id, f"provider:{provider_name}:tokens", tokens, "tokens",
                                                     task_id=task_id, actor=p))
        if calls:
            rows.append(self.budget.add_usage_record(project_id, f"provider:{provider_name}:calls", calls, "calls",
                                                     task_id=task_id, actor=p))
        if not rows:
            raise ValidationFailed("nothing to record")
        return rows
