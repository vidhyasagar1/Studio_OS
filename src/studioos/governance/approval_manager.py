"""Approval manager: requests, VERIFIED-human decisions, revocation, expiry, scoped single-use consumption.

Authority is a verified Principal (see core/identity.py). A name string never decides anything.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Callable, Optional

from ..core.database import transaction, utcnow
from ..core.exceptions import (ApprovalRequired, ConfigurationError, NotFoundError, ValidationFailed)
from ..core.exceptions import PermissionDenied
from ..core.identity import ROLE_PERMISSIONS, Actor, Permission, Principal, actor_name
from ..core.money import from_minor, to_float, to_minor
from ..core.models import (ALLOWED_CURRENCIES, CATEGORY_RISK, EVIDENCE_REQUIRED, ActionCategory, Approval,
                           ApprovalStatus, RiskLevel)

MAX_TTL_HOURS = 24 * 30
MAX_AMOUNT = 10_000_000
SPEND_CATEGORIES = frozenset({ActionCategory.PURCHASE, ActionCategory.PAID_SUBSCRIPTION})
# approvals that name a project, a maximum amount and a currency (a budget revision is scoped the same way)
SCOPED_CATEGORIES = SPEND_CATEGORIES | {ActionCategory.BUDGET_CHANGE}
# Labels of NON-human requesters (an agent or a system component). They carry no authority, so an unverified label is acceptable;
# a human requester must be a verified Principal.
_NON_HUMAN_LABEL = re.compile(r"(agent|system):[A-Za-z0-9_.-]{1,64}")
def _minor(value, currency: str) -> int:
    """Exact integer minor units (precision follows the currency); refuses anything with too many decimals."""
    return to_minor(value, currency)


_RISK_ORDER = {RiskLevel.LOW: 0, RiskLevel.MEDIUM: 1, RiskLevel.HIGH: 2, RiskLevel.CRITICAL: 3}


class ApprovalManager:
    def __init__(self, conn: sqlite3.Connection, audit=None, clock: Callable[[], datetime] = utcnow,
                 default_ttl_hours: int = 72, identity=None, owner_spend_threshold: float = 1000.0):
        self.conn, self.audit, self.clock, self.identity = conn, audit, clock, identity
        self.default_ttl_hours = default_ttl_hours
        self.policy = None                      # PolicyManager, injected by the orchestrator (project-bound decisions)
        self.owner_spend_threshold = owner_spend_threshold      # scoped approvals above this need an owner

    def _now(self) -> str:
        return self.clock().isoformat(timespec="seconds")

    def _audit(self, actor: Actor, action: str, approval_id: int, result: str = "success", **details):
        if self.audit:
            row = self.conn.execute("SELECT project_id FROM approvals WHERE id=?", (approval_id,)).fetchone()
            self.audit.log(actor, action, "approval", str(approval_id), category="approval", details=details,
                           project_id=row[0] if row else None, result=result)

    def _human(self, principal: object, permission: Permission) -> Principal:
        if self.identity is None:
            raise ConfigurationError("ApprovalManager has no IdentityService; human decisions are disabled")
        return self.identity.require_human(principal, permission)

    # ------------------------------------------------------------- requests
    def validate_request(self, category, subject: str, requested_by: Actor, details: str = "",
                         ttl_hours: Optional[int] = None, project_id: Optional[int] = None,
                         max_amount: Optional[float] = None, currency: Optional[str] = None,
                         evidence: Optional[list[str]] = None, risk: Optional[RiskLevel] = None) -> ActionCategory:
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
        if isinstance(requested_by, Principal):
            if self.identity is not None:
                self.identity.verify(requested_by)               # forged / expired / signed-out principals are refused
        elif not _NON_HUMAN_LABEL.fullmatch(str(requested_by).strip()):
            raise ValidationFailed("a human requester must be a verified principal "
                                   "(only agent:<id> and system:<component> labels are accepted as plain names)")
        if ttl_hours is not None and not (1 <= ttl_hours <= MAX_TTL_HOURS):
            raise ValidationFailed(f"ttl_hours must be between 1 and {MAX_TTL_HOURS}")
        ev = list(evidence or [])
        if len(ev) > 20 or any((not isinstance(e, str)) or not e.strip() or len(e) > 500 for e in ev):
            raise ValidationFailed("evidence: up to 20 non-empty strings of at most 500 characters")
        if cat.value in EVIDENCE_REQUIRED and (not ev or not details.strip()):
            raise ValidationFailed(f"'{cat.value}' approvals need a written reason (details) and at least one evidence reference")
        if risk is not None and _RISK_ORDER[RiskLevel(risk)] < _RISK_ORDER[CATEGORY_RISK[cat.value]]:
            raise ValidationFailed(f"risk cannot be classified below '{CATEGORY_RISK[cat.value].value}' for {cat.value}")
        if cat in SCOPED_CATEGORIES:
            if project_id is None or max_amount is None or currency is None:
                raise ValidationFailed("spend and budget-change approvals need project_id, max_amount and currency")
            if currency not in ALLOWED_CURRENCIES:
                raise ValidationFailed(f"currency must be one of {sorted(ALLOWED_CURRENCIES)}")
            _minor(max_amount, currency)                # validates type, range (<= MAX_AMOUNT) and decimals for the currency
            if self.conn.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone() is None:
                raise NotFoundError(f"project {project_id} not found")
        elif max_amount is not None or currency is not None:
            raise ValidationFailed("amount/currency only apply to purchase, subscription and budget-change approvals")
        return cat

    def request(self, category: ActionCategory, subject: str, requested_by: Actor,
                task_id: Optional[int] = None, details: str = "", ttl_hours: Optional[int] = None,
                project_id: Optional[int] = None, max_amount: Optional[float] = None,
                currency: Optional[str] = None, evidence: Optional[list[str]] = None,
                risk: Optional[RiskLevel] = None) -> Approval:
        cat = self.validate_request(category, subject, requested_by, details, ttl_hours, project_id,
                                    max_amount, currency, evidence, risk)
        if project_id is not None and isinstance(requested_by, Principal) and self.policy is not None:
            self.policy.authorize("approval.request", requested_by, project_id, resource="approval")
        level = RiskLevel(risk) if risk is not None else CATEGORY_RISK[cat.value]
        max_minor = _minor(max_amount, currency) if cat in SCOPED_CATEGORIES else None
        needs = ("change_governance" if max_minor is not None
                 and from_minor(max_minor, currency) > Decimal(str(self.owner_spend_threshold)) else "approve_requests")
        expires = (self.clock() + timedelta(hours=ttl_hours or self.default_ttl_hours)).isoformat(timespec="seconds")
        with transaction(self.conn):
            cur = self.conn.execute(
                """INSERT INTO approvals (category,subject,details,task_id,requested_by,created_at,expires_at,
                   project_id,max_amount_minor,currency,risk,evidence,required_permission) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cat.value, subject.strip(), details, task_id, actor_name(requested_by).strip(), self._now(),
                 expires, project_id, max_minor, currency, level.value, json.dumps(list(evidence or [])), needs))
            self._audit(requested_by, "approval.requested", cur.lastrowid, category=cat.value, subject=subject,
                        max_amount=max_amount, currency=currency, risk=level.value, required_permission=needs)
        return self.get(cur.lastrowid)

    # ---------------------------------------------------------------- reads
    def get(self, approval_id: int) -> Approval:
        r = self.conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"approval {approval_id} not found")
        d = dict(r)
        d["consumed"] = bool(d["consumed"])
        d["evidence"] = json.loads(d.get("evidence") or "[]")
        if d.get("max_amount_minor") is not None:
            d["max_amount"] = to_float(d["max_amount_minor"], d["currency"] or "USD")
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
            ap = self.get(approval_id)
            if ap.required_permission != Permission.APPROVE_REQUESTS.value:      # e.g. spend above the owner threshold
                who = self._human(principal, Permission(ap.required_permission))
        except Exception as e:
            self._audit(principal if isinstance(principal, (str, Principal)) else "unknown",
                        "approval.decision_refused", approval_id, result="denied", reason=str(e)[:200])
            raise
        self.expire_stale()
        ap = self.get(approval_id)
        if ap.status != ApprovalStatus.PENDING:
            raise ValidationFailed(f"approval {approval_id} is already {ap.status.value}")
        try:
            if ap.project_id is not None and self.policy is not None:
                self.policy.authorize("approval.decide", principal, ap.project_id, resource=str(approval_id))
            sole = self._check_separation_of_duties(ap, who)
        except PermissionDenied as e:
            self._audit(who, "approval.decision_refused", approval_id, result="denied", reason=str(e)[:200])
            raise
        status = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE approvals SET status=?, decided_by=?, decision_note=?, decided_at=? WHERE id=?",
                (status.value, who.id, note, self._now(), approval_id))
            self._audit(who, f"approval.{status.value}", approval_id, note=note, category=ap.category.value,
                        self_decided=sole, sole_eligible_approver=sole)
        return self.get(approval_id)

    def _check_separation_of_duties(self, ap: Approval, who: Principal) -> bool:
        """A requester may not decide their own request while another active operator holds the required permission.
        If the requester is the ONLY eligible approver (a one-person studio) the decision is allowed but recorded as
        self-decided (returns True) so it is visible in the audit log. Returns False when requester and decider differ."""
        if (ap.requested_by or "").strip().lower() != who.id.lower():
            return False
        others = [r["name"] for r in self.conn.execute("SELECT name, role FROM operators WHERE active=1")
                  if r["name"].lower() != who.id.lower() and ap.required_permission in ROLE_PERMISSIONS[r["role"]]]
        if others:
            raise PermissionDenied("separation of duties: requesters cannot decide their own request while another "
                                   "authorized approver exists")
        return True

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
                amount_minor: Optional[int] = None, currency: Optional[str] = None) -> Approval:
        """Validate and use up an approval (single use). Scope checks apply when given; amounts are integer minor units."""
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
        if amount_minor is not None:
            if ap.max_amount_minor is None or amount_minor > ap.max_amount_minor:
                raise ApprovalRequired(f"amount {to_float(amount_minor, currency or ap.currency or 'USD')} exceeds what "
                                       f"approval {approval_id} authorizes ({ap.max_amount})")
            if currency is not None and ap.currency != currency:
                raise ApprovalRequired(f"approval {approval_id} is in {ap.currency}, not {currency}")
        with transaction(self.conn):
            cur = self.conn.execute(
                "UPDATE approvals SET consumed=1 WHERE id=? AND consumed=0 AND revoked_at IS NULL", (approval_id,))
            if cur.rowcount != 1:
                raise ApprovalRequired(f"approval {approval_id} was already used")
            self._audit("system:approvals", "approval.consumed", approval_id, category=category.value)
        return self.get(approval_id)
