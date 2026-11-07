"""Readiness, activation and per-call gate for EXTERNAL AI providers (Anthropic, OpenAI).

  readiness()          read-only checklist (credentials present? flag set? client implemented? approvals? budget?
                       data-transfer approval? timeout? isolation?). Never prints or returns a secret.
  request_activation() files two PENDING critical approvals (external_api_activation + external_data_transfer) for a
                       project; a verified human with approve_requests must decide them.
  activate()           an OWNER (change_governance + project admin) re-checks everything; if all is in place it CONSUMES both
                       approvals and records a bounded activation (call budget, lifetime <= 24h) for that project and provider.
                       Refusals consume nothing. `external_api` (legacy placeholder) and local providers are never activated.
  revoke_activation()  ends an activation at once.
  authorize()/complete()  the per-call gate injected into the external clients: every single request is checked against the
                       activation (active, unexpired, calls left), the project grant and the project budget, counts the call
                       atomically BEFORE anything is sent, and is audited without the prompt text; complete() records usage.
  record_usage()       records provider usage (tokens/calls) as non-money usage rows; cost still needs the budget path.

Nothing here makes a network call itself, reads Claude Code credentials, or pays for anything."""
from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any, Optional

from ..core.database import transaction, utcnow, utcnow_iso
from ..core.exceptions import ConflictError, NotFoundError, PermissionDenied, ProviderError, ValidationFailed
from ..core.identity import Permission, PrincipalType
from ..core.models import ActionCategory, ApprovalStatus

# A provider is "implemented" only when a reviewed client exists in StudioOS. `external_api` is the legacy generic placeholder and
# stays False on purpose; `local_model`, `anthropic` and `openai` have clients (tested against a local mock server).
CLIENT_IMPLEMENTED = {"external_api": False, "local_model": True, "anthropic": True, "openai": True}
MAX_ACTIVATION_HOURS = 24
MAX_ACTIVATION_CALLS = 1000


class ProviderActivation:
    def __init__(self, providers, settings, approvals, budget, identity, policy=None, audit=None, tasks=None):
        self.providers, self.settings, self.approvals, self.budget = providers, settings, approvals, budget
        self.identity, self.policy, self.audit, self.tasks = identity, policy, audit, tasks

    def _key_present(self, provider_name: str) -> bool:
        s = self.settings
        key = {"anthropic": s.anthropic_api_key, "openai": s.openai_api_key}.get(provider_name, s.anthropic_api_key)
        return key is not None and bool(key.get_secret_value().strip())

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
        add("credentials configured", self._key_present(provider_name),
            "set" if self._key_present(provider_name) else "not set (the value is never shown)")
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
                 transfer_approval_id: int, max_calls: int = 20, hours: float = 4) -> dict:
        """Owner-only. Refuses unless every readiness check passes (refusals consume no approval). On success both approvals are
        consumed (single use) and a bounded activation is recorded: `max_calls` requests within `hours` hours."""
        p = self.identity.require_human(principal, Permission.CHANGE_GOVERNANCE)
        if self.policy is not None:
            self.policy.enforce("production", "admin", principal=p, project_id=project_id)
        prov = self.providers.get(provider_name)
        r = self.readiness(provider_name, project_id, activation_approval_id, transfer_approval_id)
        problems = [c["check"] for c in r["checks"] if not c["ok"]]
        if not getattr(prov, "external", False):
            problems.append("provider is external (local providers need no activation)")
        if (isinstance(max_calls, bool) or not isinstance(max_calls, int) or not 1 <= max_calls <= MAX_ACTIVATION_CALLS
                or isinstance(hours, bool) or not isinstance(hours, (int, float)) or not 0 < hours <= MAX_ACTIVATION_HOURS):
            raise ValidationFailed(f"max_calls must be 1..{MAX_ACTIVATION_CALLS} and hours must be above 0 and at most "
                                   f"{MAX_ACTIVATION_HOURS}")
        if problems:
            if self.audit:
                self.audit.log(p, "provider.activation_refused", "provider", provider_name, category="governance",
                               project_id=project_id, result="denied", details={"failed_checks": problems})
            raise PermissionDenied("provider activation refused; unmet: " + ", ".join(problems))
        expires = (utcnow() + timedelta(hours=hours)).isoformat(timespec="seconds")
        conn = self.policy.access.conn
        with transaction(conn):
            self.approvals.consume(activation_approval_id, ActionCategory.EXTERNAL_API_ACTIVATION, project_id=project_id)
            self.approvals.consume(transfer_approval_id, ActionCategory.EXTERNAL_DATA_TRANSFER, project_id=project_id)
            cur = conn.execute(
                "INSERT INTO provider_activations (project_id,provider,activated_by,activation_approval_id,transfer_approval_id,"
                "max_calls,activated_at,expires_at) VALUES (?,?,?,?,?,?,?,?)",
                (project_id, provider_name, p.id, activation_approval_id, transfer_approval_id, max_calls, utcnow_iso(), expires))
            if self.audit:
                self.audit.log(p, "provider.activated", "provider", provider_name, category="governance", project_id=project_id,
                               details={"activation_id": cur.lastrowid, "max_calls": max_calls, "expires_at": expires,
                                        "approvals": [activation_approval_id, transfer_approval_id]})
        return self.activation(cur.lastrowid)

    def activation(self, activation_id: int) -> dict:
        row = self.policy.access.conn.execute("SELECT * FROM provider_activations WHERE id=?", (activation_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"activation {activation_id} not found")
        return dict(row)

    def active_activation(self, project_id: int, provider_name: str) -> Optional[dict]:
        """The usable activation (not revoked, not expired, calls left) or None. Read-only."""
        if self.policy is None or self.policy.access is None:
            return None
        row = self.policy.access.conn.execute(
            "SELECT * FROM provider_activations WHERE project_id=? AND provider=? AND revoked_at IS NULL AND expires_at>? "
            "AND calls_used<max_calls ORDER BY id DESC LIMIT 1", (project_id, provider_name, utcnow_iso())).fetchone()
        return dict(row) if row else None

    def activations(self, project_id: int, principal) -> list[dict]:
        self.policy.authorize("task.read", principal, project_id, resource="provider-activations")
        return [dict(r) for r in self.policy.access.conn.execute(
            "SELECT * FROM provider_activations WHERE project_id=? ORDER BY id", (project_id,))]

    def revoke_activation(self, activation_id: int, principal, reason: str) -> dict:
        """A project admin with `operate` may switch an activation off at once (restricting moves are never blocked)."""
        row = self.activation(activation_id)
        p = self.identity.require_human(principal, Permission.OPERATE)
        self.policy.enforce("production", "admin", principal=p, project_id=row["project_id"], resource=f"provider:{row['provider']}")
        if not reason or not reason.strip():
            raise ValidationFailed("a reason is required to revoke an activation")
        conn = self.policy.access.conn
        with transaction(conn):
            cur = conn.execute("UPDATE provider_activations SET revoked_at=?, revoked_by=?, revoke_reason=? "
                               "WHERE id=? AND revoked_at IS NULL", (utcnow_iso(), p.id, reason.strip()[:300], activation_id))
            if cur.rowcount != 1:
                raise ConflictError(f"activation {activation_id} is already revoked")
            if self.audit:
                self.audit.log(p, "provider.activation_revoked", "provider", row["provider"], category="governance",
                               project_id=row["project_id"], details={"activation_id": activation_id, "reason": reason.strip()[:200]})
        return self.activation(activation_id)

    # ------------------------------------------------------------ per-call gate (the CallGate the external clients require)
    def authorize(self, request, provider_name: str) -> dict[str, Any]:
        """Called by an external client immediately BEFORE it sends anything. Raises ProviderError to refuse. The call is counted
        atomically first, so concurrent requests can never exceed the activation's budget. The prompt is never recorded."""
        from .http_chat import prompt_fingerprint
        try:
            task = self.tasks.get_task(request.task_id)
        except Exception:
            raise ProviderError(f"{provider_name}: the task for this request is unknown; refusing to send") from None
        pid = task.project_id
        conn = self.policy.access.conn
        refusal, row = None, None
        with transaction(conn):
            if not self.settings.external_api_enabled:
                refusal = "external APIs are disabled (STUDIOOS_EXTERNAL_API_ENABLED=false)"
            elif not self.project_permitted(provider_name, pid):
                refusal = "the provider is not granted to this project"
            else:
                s = self.budget.summary(pid)
                if s.approved is None or s.approved <= 0 or (s.available or 0) <= 0:
                    refusal = "the project has no approved budget with headroom left"
            if refusal is None:
                cur = conn.execute(
                    "UPDATE provider_activations SET calls_used=calls_used+1 WHERE id=(SELECT id FROM provider_activations "
                    "WHERE project_id=? AND provider=? AND revoked_at IS NULL AND expires_at>? AND calls_used<max_calls "
                    "ORDER BY id DESC LIMIT 1)", (pid, provider_name, utcnow_iso()))
                if cur.rowcount != 1:
                    refusal = "no active activation with calls left (activate it first; activations expire and are limited)"
                else:
                    row = conn.execute("SELECT id, calls_used, max_calls FROM provider_activations WHERE project_id=? AND "
                                       "provider=? AND revoked_at IS NULL ORDER BY id DESC LIMIT 1", (pid, provider_name)).fetchone()
        if refusal is not None:
            if self.audit:
                self.audit.log("system:providers", "provider.call_refused", "provider", provider_name, category="governance",
                               project_id=pid, result="denied", details={"reason": refusal, "task_id": request.task_id})
            raise ProviderError(f"{provider_name}: nothing was sent: {refusal}")
        ticket = {"activation_id": row["id"], "project_id": pid, "task_id": request.task_id, "provider": provider_name,
                  "call_number": row["calls_used"], "of": row["max_calls"]}
        if self.audit:
            self.audit.log("system:providers", "provider.call_authorized", "provider", provider_name, category="governance",
                           project_id=pid, details={**ticket, **prompt_fingerprint(request.prompt)})
        return ticket

    def complete(self, ticket: dict, result) -> None:
        """Record the outcome of an authorized call: an audit row and non-money usage rows (never the prompt or the answer)."""
        system = self.identity.issue_system("providers")
        usage = result.usage or {}
        tokens = float(usage.get("input_tokens", 0) or 0) + float(usage.get("output_tokens", 0) or 0)
        if self.audit:
            self.audit.log(system, "provider.call_completed", "provider", ticket["provider"], category="governance",
                           project_id=ticket["project_id"],
                           result="success" if result.status.value == "executed" else "failure",
                           details={"activation_id": ticket["activation_id"], "task_id": ticket["task_id"],
                                    "status": result.status.value, "duration_ms": result.duration_ms,
                                    "input_tokens": usage.get("input_tokens", 0), "output_tokens": usage.get("output_tokens", 0),
                                    "error": (result.error or "")[:200]})
        self.record_usage(ticket["provider"], ticket["project_id"], system, tokens=tokens, calls=1, task_id=ticket["task_id"])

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
