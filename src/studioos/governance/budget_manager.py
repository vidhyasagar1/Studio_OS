"""Budget manager: approved allocations, planned spend, and a governed, append-only expenditure ledger.

Rules (enforced here AND by database triggers):
* The approved budget changes only through `set_approved_budget` by a verified human with
  approve_budget; every change is an immutable row in `budget_allocations`.
* There is NO bypass flag. Every actual expenditure needs: positive amount, currency (matching the
  project's allocation), project, expense category, a unique reference (invoice/receipt), an approved
  allocation with headroom, a single-use scoped approval (project + max amount + currency) and a
  verified human recorder with record_expenditure. Anything else is rejected AND the attempt is recorded.
* Non-financial usage (time, free-tier calls) goes to `usage_records`, never to the ledger.
* Ledger rows cannot be updated or deleted.
"""
from __future__ import annotations

import sqlite3
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import (ApprovalRequired, BudgetError, ConfigurationError, PermissionDenied,
                               StudioOSError, ValidationFailed)
from ..core.identity import Actor, Permission, Principal, actor_name
from ..core.models import (ALLOWED_CURRENCIES, ActionCategory, BudgetCategory, BudgetEntry, BudgetKind,
                           BudgetSummary)

CATEGORY_GATE = {
    BudgetCategory.SUBSCRIPTION: ActionCategory.PAID_SUBSCRIPTION,
    BudgetCategory.API: ActionCategory.PAID_SUBSCRIPTION,
    BudgetCategory.ASSET: ActionCategory.PURCHASE,
    BudgetCategory.SERVICE: ActionCategory.PURCHASE,
    BudgetCategory.OTHER: ActionCategory.PURCHASE,
}
MAX_AMOUNT = 10_000_000.0
EPS = 1e-9


def money(amount: Any, *, allow_zero: bool = False) -> float:
    """Validate a monetary amount: finite number, <= 2 decimals, within bounds."""
    if isinstance(amount, bool) or not isinstance(amount, (int, float, Decimal, str)):
        raise BudgetError("amount must be a number")
    try:
        d = Decimal(str(amount))
    except InvalidOperation:
        raise BudgetError("amount is not a valid number") from None
    if not d.is_finite():
        raise BudgetError("amount must be finite")
    if d.as_tuple().exponent < -2:
        raise BudgetError("amount may have at most 2 decimal places")
    if d < 0 or (d == 0 and not allow_zero) or d > Decimal(str(MAX_AMOUNT)):
        raise BudgetError(f"amount must be {'>= 0' if allow_zero else '> 0'} and <= {MAX_AMOUNT:,.0f}")
    return float(d)


def currency_code(code: Any) -> str:
    if not isinstance(code, str) or code not in ALLOWED_CURRENCIES:
        raise BudgetError(f"currency must be one of {sorted(ALLOWED_CURRENCIES)}")
    return code


class BudgetManager:
    def __init__(self, conn: sqlite3.Connection, tasks, approvals, audit=None, identity=None,
                 default_currency: str = "USD"):
        self.conn, self.tasks, self.approvals, self.audit, self.identity = conn, tasks, approvals, audit, identity
        self.default_currency = currency_code(default_currency)

    def _audit(self, actor: Actor, action: str, project_id, **details):
        if self.audit:
            self.audit.log(actor, action, "project", str(project_id), category="budget", details=details)

    def _human(self, principal: object, permission: Permission) -> Principal:
        if self.identity is None:
            raise ConfigurationError("BudgetManager has no IdentityService; financial operations are disabled")
        return self.identity.require_human(principal, permission)

    def _allocation(self, project_id: int) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM budget_allocations WHERE project_id=? ORDER BY id DESC LIMIT 1", (project_id,)).fetchone()

    def _spent(self, project_id: int) -> float:
        return float(self.conn.execute(
            "SELECT ROUND(IFNULL(SUM(amount),0),2) FROM budget_entries WHERE project_id=? AND kind='actual'",
            (project_id,)).fetchone()[0])

    # ----------------------------------------------------------- allocations
    def set_approved_budget(self, project_id: int, amount: float, principal: Principal,
                            currency: Optional[str] = None, note: str = "") -> BudgetSummary:
        who = self._human(principal, Permission.APPROVE_BUDGET)
        amount = money(amount, allow_zero=True)
        self.tasks.get_project(project_id)
        current = self._allocation(project_id)
        cur = currency_code(currency or (current["currency"] if current else self.default_currency))
        spent = self._spent(project_id)
        if current and cur != current["currency"] and self.entries(project_id):
            raise BudgetError(f"project already has records in {current['currency']}; currency cannot change")
        if amount + EPS < spent:
            raise BudgetError(f"approved budget {amount} is below actual spend {spent}")
        with transaction(self.conn):
            self.conn.execute(
                "INSERT INTO budget_allocations (project_id,amount,currency,approved_by,note,created_at) VALUES (?,?,?,?,?,?)",
                (project_id, amount, cur, who.id, note, utcnow_iso()))
            self.conn.execute("UPDATE projects SET approved_budget=? WHERE id=?", (amount, project_id))
            self._audit(who, "budget.approved", project_id, amount=amount, currency=cur,
                        previous=current["amount"] if current else None, note=note)
        return self.summary(project_id)

    def allocations(self, project_id: int) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM budget_allocations WHERE project_id=? ORDER BY id", (project_id,))]

    # ---------------------------------------------------------------- planned
    def add_planned(self, project_id: int, amount: float, category: BudgetCategory = BudgetCategory.OTHER,
                    description: str = "", task_id: Optional[int] = None, actor: Actor = "human",
                    currency: Optional[str] = None) -> BudgetEntry:
        amount = money(amount)
        self.tasks.get_project(project_id)
        if task_id is not None:
            self.tasks.get_task(task_id)
        alloc = self._allocation(project_id)
        cur = currency_code(currency or (alloc["currency"] if alloc else self.default_currency))
        if alloc and cur != alloc["currency"]:
            raise BudgetError(f"project budget is in {alloc['currency']}")
        with transaction(self.conn):
            c = self.conn.execute(
                """INSERT INTO budget_entries (project_id,task_id,kind,category,amount,currency,description,
                   recorded_by,created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                (project_id, task_id, BudgetKind.PLANNED.value, BudgetCategory(category).value, amount, cur,
                 description, actor_name(actor), utcnow_iso()))
            self._audit(actor, "budget.planned", project_id, amount=amount, currency=cur,
                        category=BudgetCategory(category).value)
        return self.entry(c.lastrowid)

    # ----------------------------------------------------------------- actual
    def add_actual(self, project_id: int, amount: float, currency: str, category: BudgetCategory,
                   reference: str, approval_id: Optional[int], principal: Principal,
                   description: str = "", task_id: Optional[int] = None) -> BudgetEntry:
        """Record real expenditure. Every rejection is itself recorded (budget_rejections + audit)."""
        try:
            return self._add_actual(project_id, amount, currency, category, reference, approval_id,
                                    principal, description, task_id)
        except (StudioOSError, sqlite3.IntegrityError) as e:
            self._record_rejection(project_id, amount, currency, category, reference, principal, str(e))
            if isinstance(e, sqlite3.IntegrityError):
                raise BudgetError(f"expenditure rejected by ledger constraints: {e}") from e
            raise

    def _add_actual(self, project_id, amount, currency, category, reference, approval_id, principal,
                    description, task_id) -> BudgetEntry:
        who = self._human(principal, Permission.RECORD_EXPENDITURE)
        amount = money(amount)
        cur = currency_code(currency)
        try:
            cat = BudgetCategory(category)
        except ValueError:
            raise BudgetError(f"unknown expense category '{category}'") from None
        reference = (reference or "").strip() if isinstance(reference, str) else ""
        if not reference or len(reference) > 120:
            raise BudgetError("a reference (invoice/receipt id, max 120 chars) is required")
        if len(description) > 2000:
            raise ValidationFailed("description too long")
        self.tasks.get_project(project_id)
        if task_id is not None:
            self.tasks.get_task(task_id)
        with transaction(self.conn):                       # BEGIN IMMEDIATE: no concurrent overspend
            alloc = self._allocation(project_id)
            if alloc is None:
                raise BudgetError("no approved budget allocation: a human must approve a budget first")
            if cur != alloc["currency"]:
                raise BudgetError(f"project budget is in {alloc['currency']}, not {cur}")
            spent = self._spent(project_id)
            if spent + amount > alloc["amount"] + EPS:
                raise BudgetError(f"spend {amount:.2f} would exceed the approved budget "
                                  f"({max(alloc['amount'] - spent, 0):.2f} {cur} remaining)")
            if self.conn.execute("SELECT 1 FROM budget_entries WHERE project_id=? AND kind='actual' AND reference=?",
                                 (project_id, reference)).fetchone():
                raise BudgetError(f"duplicate expenditure: reference '{reference}' is already recorded")
            self.approvals.consume(approval_id, CATEGORY_GATE[cat], project_id=project_id, amount=amount,
                                   currency=cur)
            c = self.conn.execute(
                """INSERT INTO budget_entries (project_id,task_id,kind,category,amount,currency,reference,
                   description,approval_id,recorded_by,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (project_id, task_id, BudgetKind.ACTUAL.value, cat.value, amount, cur, reference, description,
                 approval_id, who.id, utcnow_iso()))
            self._audit(who, "budget.actual_recorded", project_id, amount=amount, currency=cur,
                        category=cat.value, reference=reference, approval_id=approval_id)
        return self.entry(c.lastrowid)

    def _record_rejection(self, project_id, amount, currency, category, reference, principal, reason: str) -> None:
        def num(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        attempted_by = actor_name(principal) if isinstance(principal, (str, Principal)) else "unknown"
        try:
            with transaction(self.conn):
                self.conn.execute(
                    """INSERT INTO budget_rejections (project_id,amount,currency,category,reference,reason,
                       attempted_by,at) VALUES (?,?,?,?,?,?,?,?)""",
                    (project_id if isinstance(project_id, int) else None, num(amount),
                     str(currency)[:8] if currency is not None else None,
                     str(getattr(category, "value", category))[:40], str(reference)[:120] if reference else None,
                     reason[:500], attempted_by[:80], utcnow_iso()))
            self._audit(principal if isinstance(principal, (str, Principal)) else "unknown",
                        "budget.expenditure_rejected", project_id, reason=reason[:300],
                        amount=num(amount), currency=currency, reference=reference)
        except sqlite3.Error:
            pass  # recording a rejection must never mask the original error

    def rejections(self, project_id: Optional[int] = None) -> list[dict]:
        q, args = "SELECT * FROM budget_rejections", ()
        if project_id is not None:
            q, args = q + " WHERE project_id=?", (project_id,)
        return [dict(r) for r in self.conn.execute(q + " ORDER BY id", args)]

    # ------------------------------------------------------- non-financial use
    def add_usage_record(self, project_id: int, kind: str, quantity: float, unit: str, description: str = "",
                         task_id: Optional[int] = None, actor: Actor = "human") -> dict:
        """Time, free-tier calls, quotas... NEVER money. Cannot affect budget totals."""
        self.tasks.get_project(project_id)
        if not kind.strip() or not unit.strip():
            raise ValidationFailed("kind and unit are required")
        if isinstance(quantity, bool) or not isinstance(quantity, (int, float)) or quantity != quantity \
                or quantity < 0 or quantity > 1e9:
            raise ValidationFailed("quantity must be a non-negative number")
        with transaction(self.conn):
            c = self.conn.execute(
                "INSERT INTO usage_records (project_id,task_id,kind,quantity,unit,description,recorded_by,created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (project_id, task_id, kind.strip(), quantity, unit.strip(), description, actor_name(actor), utcnow_iso()))
            self._audit(actor, "budget.usage_recorded", project_id, kind=kind, quantity=quantity, unit=unit)
        return dict(self.conn.execute("SELECT * FROM usage_records WHERE id=?", (c.lastrowid,)).fetchone())

    def usage_records(self, project_id: int) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM usage_records WHERE project_id=? ORDER BY id", (project_id,))]

    # ------------------------------------------------------------------ reads
    def entry(self, entry_id: int) -> BudgetEntry:
        return BudgetEntry(**dict(self.conn.execute("SELECT * FROM budget_entries WHERE id=?", (entry_id,)).fetchone()))

    def entries(self, project_id: int) -> list[BudgetEntry]:
        return [BudgetEntry(**dict(r)) for r in self.conn.execute(
            "SELECT * FROM budget_entries WHERE project_id=? ORDER BY id", (project_id,))]

    def summary(self, project_id: int) -> BudgetSummary:
        self.tasks.get_project(project_id)
        alloc = self._allocation(project_id)
        totals = {r["kind"]: r["t"] for r in self.conn.execute(
            "SELECT kind, ROUND(SUM(amount),2) AS t FROM budget_entries WHERE project_id=? GROUP BY kind", (project_id,))}
        by_cat = {r["category"]: r["t"] for r in self.conn.execute(
            "SELECT category, ROUND(SUM(amount),2) AS t FROM budget_entries WHERE project_id=? AND kind='actual' "
            "GROUP BY category", (project_id,))}
        actual, planned = float(totals.get("actual", 0.0)), float(totals.get("planned", 0.0))
        approved = float(alloc["amount"]) if alloc else None
        return BudgetSummary(
            project_id=project_id, currency=alloc["currency"] if alloc else None, approved=approved,
            planned=planned, actual=actual, remaining=None if approved is None else round(approved - actual, 2),
            by_category=by_cat, over_budget=approved is not None and actual > approved + EPS,
            planned_exceeds_approved=approved is not None and planned > approved + EPS)
