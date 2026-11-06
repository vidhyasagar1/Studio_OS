"""Approval manager: requests, VERIFIED-human decisions, revocation, expiry, scoped single-use consumption.

Authority is a verified Principal (see core/identity.py). A name string never decides anything.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Callable, Optional

from ..core.database import transaction, utcnow
from ..core.exceptions import (ApprovalRequired, ConfigurationError, NotFoundError, ValidationFailed)
from ..core.identity import Actor, Permission, Principal, actor_name
from ..core.models import ALLOWED_CURRENCIES, ActionCategory, Approval, ApprovalStatus

MAX_TTL_HOURS = 24 * 30
MAX_AMOUNT = 10_000_000
SPEND_CATEGORIES = frozenset({ActionCategory.PURCHASE, ActionCategory.PAID_SUBSCRIPTION})


class ApprovalManager:
    def __init__(self, conn: sqlite3.Connection, audit=None, clock: Callable[[], datetime] = utcnow,
                 default_ttl_hours: int = 72, identity=None):
        self.conn, self.audit, self.clock, self.identity = conn, audit, clock, identity
        self.default_ttl_hours = default_ttl_hours

    def _now(self) -> str:
        return self.clock().isoformat(timespec="seconds")

    def _audit(self, actor: Actor, action: str, approval_id: int, **details):
        if self.audit:
            self.audit.log(actor, action, "approval", str(approval_id), category="approval", details=details)

    def _human(self, principal: object, permission: Permission) -> Principal:
        if self.identity is None:
            raise ConfigurationError("ApprovalManager has no IdentityService; human decisions are disabled")
        return self.identity.require_human(principal, permission)

    # ------------------------------------------------------------- requests
    def validate_request(self, category, subject: str, requested_by: Actor, details: str = "",
                         ttl_hours: Optional[int] = None, project_id: Optional[int] = None,
                         max_amount: Optional[float] = None, currency: Optional[str] = None) -> ActionCategory:
        try:
            cat = ActionCategory(category)
        except ValueError:
            raise ValidationFailed(f"unknown approval category '{category}'") from None
        if not subject or not subject.strip():
            raise ValidationFailed("approval subject required")
        if len(subject) > 300 or len(details) > 10_000:
            raise ValidationFailed("approval text too long")
        if not actor_name(requested_by).strip():
            raise ValidationFailed("requested_by required")
        if ttl_hours is not None and not (1 <= ttl_hours <= MAX_TTL_HOURS):
            raise ValidationFailed(f"ttl_hours must be between 1 and {MAX_TTL_HOURS}")
        if cat in SPEND_CATEGORIES:
            if project_id is None or max_amount is None or currency is None:
                raise ValidationFailed("spend approvals need project_id, max_amount and currency")
            if not isinstance(max_amount, (int, float)) or not (0 < max_amount <= MAX_AMOUNT) or max_amount != max_amount:
                raise ValidationFailed(f"max_amount must be > 0 and <= {MAX_AMOUNT}")
            if currency not in ALLOWED_CURRENCIES:
                raise ValidationFailed(f"currency must be one of {sorted(ALLOWED_CURRENCIES)}")
            if self.conn.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone() is None:
                raise NotFoundError(f"project {project_id} not found")
        elif max_amount is not None or currency is not None:
            raise ValidationFailed("amount/currency only apply to purchase and subscription approvals")
        return cat

    def request(self, category: ActionCategory, subject: str, requested_by: Actor,
                task_id: Optional[int] = None, details: str = "", ttl_hours: Optional[int] = None,
                project_id: Optional[int] = None, max_amount: Optional[float] = None,
                currency: Optional[str] = None) -> Approval:
        cat = self.validate_request(category, subject, requested_by, details, ttl_hours, project_id,
                                    max_amount, currency)
        expires = (self.clock() + timedelta(hours=ttl_hours or self.default_ttl_hours)).isoformat(timespec="seconds")
        with transaction(self.conn):
            cur = self.conn.execute(
                """INSERT INTO approvals (category,subject,details,task_id,requested_by,created_at,expires_at,
                   project_id,max_amount,currency) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (cat.value, subject.strip(), details, task_id, actor_name(requested_by).strip(), self._now(),
                 expires, project_id, max_amount, currency))
            self._audit(requested_by, "approval.requested", cur.lastrowid, category=cat.value, subject=subject,
                        project_id=project_id, max_amount=max_amount, currency=currency)
        return self.get(cur.lastrowid)

    # ---------------------------------------------------------------- reads
    def get(self, approval_id: int) -> Approval:
        r = self.conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"approval {approval_id} not found")
        d = dict(r)
        d["consumed"] = bool(d["consumed"])
        return Approval(**d)

    def list(self, status: Optional[ApprovalStatus] = None) -> list[Approval]:
        self.expire_stale()
        q, args = "SELECT id FROM approvals", ()
        if status:
            q, args = q + " WHERE status=?", (status.value,)
        return [self.get(r[0]) for r in self.conn.execute(q + " ORDER BY id", args)]

    def pending(self) -> list[Approval]:
        return self.list(ApprovalStatus.PENDING)

    def history(self, approval_id: int):
        self.get(approval_id)
        return self.audit.query(entity_type="approval", entity_id=str(approval_id), limit=100) if self.audit else []

    # ------------------------------------------------------------- decisions
    def expire_stale(self) -> int:
        now = self._now()
        with transaction(self.conn):
            ids = [r[0] for r in self.conn.execute(
                "SELECT id FROM approvals WHERE status='pending' AND expires_at < ?", (now,))]
            for i in ids:
                self.conn.execute("UPDATE approvals SET status='expired' WHERE id=?", (i,))
                self._audit("system:approvals", "approval.expired", i)
        return len(ids)

    def decide(self, approval_id: int, approve: bool, principal: Principal, note: str = "") -> Approval:
        """Only a VERIFIED human with approve_requests authority can decide. Agents, system principals,
        forged/expired principals and plain name strings are refused (and the refusal is audited)."""
        try:
            who = self._human(principal, Permission.APPROVE_REQUESTS)
        except Exception as e:
            self._audit(actor_name(principal) if isinstance(principal, (str, Principal)) else "unknown",
                        "approval.decision_refused", approval_id, reason=str(e)[:200])
            raise
        self.expire_stale()
        ap = self.get(approval_id)
        if ap.status != ApprovalStatus.PENDING:
            raise ValidationFailed(f"approval {approval_id} is already {ap.status.value}")
        status = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE approvals SET status=?, decided_by=?, decision_note=?, decided_at=? WHERE id=?",
                (status.value, who.id, note, self._now(), approval_id))
            self._audit(who, f"approval.{status.value}", approval_id, note=note, category=ap.category.value)
        return self.get(approval_id)

    def revoke(self, approval_id: int, principal: Principal, reason: str) -> Approval:
        """Withdraw an approval. Later consume()/execution checks refuse it."""
        who = self._human(principal, Permission.APPROVE_REQUESTS)
        if not reason or not reason.strip():
            raise ValidationFailed("a revocation reason is required")
        ap = self.get(approval_id)
        if ap.status != ApprovalStatus.APPROVED:
            raise ValidationFailed(f"only an approved approval can be revoked (is {ap.status.value})")
        if ap.revoked:
            raise ValidationFailed(f"approval {approval_id} is already revoked")
        with transaction(self.conn):
            self.conn.execute("UPDATE approvals SET revoked_at=?, revoked_by=?, revocation_reason=? WHERE id=?",
                              (self._now(), who.id, reason.strip(), approval_id))
            self._audit(who, "approval.revoked", approval_id, reason=reason.strip(), was_consumed=ap.consumed)
        return self.get(approval_id)

    def is_valid_gate(self, approval_id: Optional[int], category: ActionCategory) -> bool:
        """True if the approval exists, matches, is approved and not revoked (used at the execution boundary)."""
        if approval_id is None:
            return False
        try:
            ap = self.get(approval_id)
        except NotFoundError:
            return False
        return ap.category == category and ap.status == ApprovalStatus.APPROVED and not ap.revoked

    def consume(self, approval_id: Optional[int], category: ActionCategory, project_id: Optional[int] = None,
                amount: Optional[float] = None, currency: Optional[str] = None) -> Approval:
        """Validate and use up an approval (single use). Scope checks apply when given."""
        if approval_id is None:
            raise ApprovalRequired(f"human approval required for '{category.value}'")
        try:
            ap = self.get(approval_id)
        except NotFoundError:
            raise ApprovalRequired(f"approval {approval_id} does not exist") from None
        if ap.category != category:
            raise ApprovalRequired(f"approval {approval_id} is for '{ap.category.value}', not '{category.value}'")
        if ap.status != ApprovalStatus.APPROVED:
            raise ApprovalRequired(f"approval {approval_id} is {ap.status.value}")
        if ap.revoked:
            raise ApprovalRequired(f"approval {approval_id} was revoked")
        if ap.expires_at < self._now():
            raise ApprovalRequired(f"approval {approval_id} has expired")
        if project_id is not None and ap.project_id is not None and ap.project_id != project_id:
            raise ApprovalRequired(f"approval {approval_id} is for a different project")
        if amount is not None:
            if ap.max_amount is None or amount > ap.max_amount + 1e-9:
                raise ApprovalRequired(f"amount {amount} exceeds what approval {approval_id} authorizes "
                                       f"({ap.max_amount})")
            if currency is not None and ap.currency != currency:
                raise ApprovalRequired(f"approval {approval_id} is in {ap.currency}, not {currency}")
        with transaction(self.conn):
            cur = self.conn.execute(
                "UPDATE approvals SET consumed=1 WHERE id=? AND consumed=0 AND revoked_at IS NULL", (approval_id,))
            if cur.rowcount != 1:
                raise ApprovalRequired(f"approval {approval_id} was already used")
            self._audit("system:approvals", "approval.consumed", approval_id, category=category.value)
        return self.get(approval_id)
