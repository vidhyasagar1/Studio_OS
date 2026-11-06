"""Budget manager: approved allocations, category limits, planned cost, reservations, and a governed ledger.

Four different things are never mixed:
  proposed cost      -> `add_planned` (a plan; no authority, never counted against the budget)
  approved commitment-> `reserve` (needs an approved scoped approval; holds funds so others cannot spend them)
  reserved funds     -> the active reservations, subtracted from what is still available
  actual expenditure -> `add_actual` (the ledger; append-only)

Rules (enforced here AND by database triggers):
* The approved budget is set by a verified human with approve_budget; REVISING it needs an approved
  budget_change approval; every revision is an immutable allocation row.
* There is NO bypass flag. Actual expenditure needs: positive amount (<=2 decimals), currency equal to the project's,
  expense category, a unique reference (invoice/receipt id), headroom (approved - actual - other reservations),
  headroom within the category limit if one is set, a single-use scoped approval (or an active reservation that
  carries one), a verified human recorder with record_expenditure, and it writes an audit record.
* Every rejected attempt is recorded (`budget_rejections` + audit). Ledger, allocations, limits are append-only.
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
                           BudgetReservation, BudgetSummary)

_C = BudgetCategory
CATEGORY_GATE = {
    _C.SUBSCRIPTION: ActionCategory.PAID_SUBSCRIPTION, _C.API: ActionCategory.PAID_SUBSCRIPTION,
    _C.AI_SERVICES: ActionCategory.PAID_SUBSCRIPTION, _C.SOFTWARE_LICENSES: ActionCategory.PAID_SUBSCRIPTION,
    _C.ASSET: ActionCategory.PURCHASE, _C.SERVICE: ActionCategory.PURCHASE, _C.OTHER: ActionCategory.PURCHASE,
    _C.CONTRACTORS: ActionCategory.PURCHASE, _C.ART_ANIMATION: ActionCategory.PURCHASE,
    _C.AUDIO: ActionCategory.PURCHASE, _C.HARDWARE: ActionCategory.PURCHASE, _C.MARKETING: ActionCategory.PURCHASE,
    _C.TESTING: ActionCategory.PURCHASE, _C.PUBLISHING: ActionCategory.PURCHASE,
    _C.INFRASTRUCTURE: ActionCategory.PURCHASE,
}
MAX_AMOUNT = 10_000_000.0
_CENT = Decimal("0.01")


def cents(amount: Any) -> int:
    """Exact integer minor units of an amount that already passed `money()` (or was read from a guarded column).
    All comparisons and sums in this module are done on these integers, never on floats."""
    return int((Decimal(str(amount)) / _CENT).to_integral_value())


def from_cents(value: int) -> float:
    return float(Decimal(int(value)) * _CENT)


_SUM_CENTS = "IFNULL(SUM(CAST(ROUND(amount * 100) AS INTEGER)), 0)"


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


def category_of(value: Any) -> BudgetCategory:
    try:
        return BudgetCategory(value)
    except ValueError:
        raise BudgetError(f"unknown expense category '{value}'") from None


class BudgetManager:
    def __init__(self, conn: sqlite3.Connection, tasks, approvals, audit=None, identity=None,
                 default_currency: str = "USD", policy=None):
        self.conn, self.tasks, self.approvals, self.audit, self.identity = conn, tasks, approvals, audit, identity
        self.default_currency = currency_code(default_currency)
        self.policy = policy

    def _audit(self, actor: Actor, action: str, project_id, result: str = "success", **details):
        if self.audit:
            self.audit.log(actor, action, "project", str(project_id), category="budget", details=details,
                           project_id=project_id if isinstance(project_id, int) else None, result=result)

    def _human(self, principal: object, permission: Permission) -> Principal:
        if self.identity is None:
            raise ConfigurationError("BudgetManager has no IdentityService; financial operations are disabled")
        return self.identity.require_human(principal, permission)

    def _allocation(self, project_id: int) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM budget_allocations WHERE project_id=? ORDER BY id DESC LIMIT 1", (project_id,)).fetchone()

    def _spent_c(self, project_id: int, category: Optional[str] = None) -> int:
        q, a = f"SELECT {_SUM_CENTS} FROM budget_entries WHERE project_id=? AND kind='actual'", [project_id]
        if category:
            q, a = q + " AND category=?", [*a, category]
        return int(self.conn.execute(q, a).fetchone()[0])

    def _reserved_c(self, project_id: int, category: Optional[str] = None, exclude: Optional[int] = None) -> int:
        q, a = f"SELECT {_SUM_CENTS} FROM budget_reservations WHERE project_id=? AND status='active'", [project_id]
        if category:
            q, a = q + " AND category=?", [*a, category]
        if exclude:
            q, a = q + " AND id<>?", [*a, exclude]
        return int(self.conn.execute(q, a).fetchone()[0])

    def _spent(self, project_id: int, category: Optional[str] = None) -> float:
        return from_cents(self._spent_c(project_id, category))

    def _reserved(self, project_id: int, category: Optional[str] = None, exclude: Optional[int] = None) -> float:
        return from_cents(self._reserved_c(project_id, category, exclude))

    def _limit(self, project_id: int, category: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM budget_category_limits WHERE project_id=? AND category=? ORDER BY id DESC LIMIT 1",
            (project_id, category)).fetchone()

    def _check_headroom(self, project_id: int, cat: BudgetCategory, amount: float, currency: str,
                        exclude_reservation: Optional[int] = None) -> sqlite3.Row:
        alloc = self._allocation(project_id)
        if alloc is None:
            raise BudgetError("no approved budget allocation: a human must approve a budget first")
        if currency != alloc["currency"]:
            raise BudgetError(f"project budget is in {alloc['currency']}, not {currency}")
        want = cents(amount)
        committed = self._spent_c(project_id) + self._reserved_c(project_id, exclude=exclude_reservation)
        if committed + want > cents(alloc["amount"]):
            raise BudgetError(f"{amount:.2f} would exceed the approved budget "
                              f"({from_cents(max(cents(alloc['amount']) - committed, 0)):.2f} {currency} still available)")
        lim = self._limit(project_id, cat.value)
        if lim is not None:
            used = self._spent_c(project_id, cat.value) + self._reserved_c(project_id, cat.value, exclude=exclude_reservation)
            if used + want > cents(lim["amount"]):
                raise BudgetError(f"{amount:.2f} would exceed the {cat.value} category limit "
                                  f"({from_cents(max(cents(lim['amount']) - used, 0)):.2f} {currency} left)")
        return alloc

    # ----------------------------------------------------------- allocations
    def set_approved_budget(self, project_id: int, amount: float, principal: Principal,
                            currency: Optional[str] = None, note: str = "",
                            approval_id: Optional[int] = None) -> BudgetSummary:
        """First allocation: needs approve_budget. A REVISION also needs an approved, scoped budget_change approval."""
        who = self._human(principal, Permission.APPROVE_BUDGET)
        amount = money(amount, allow_zero=True)
        self.tasks.get_project(project_id)
        current = self._allocation(project_id)
        cur = currency_code(currency or (current["currency"] if current else self.default_currency))
        if current and cur != current["currency"] and self.entries(project_id):
            raise BudgetError(f"project already has records in {current['currency']}; currency cannot change")
        committed = self._spent_c(project_id) + self._reserved_c(project_id)
        if cents(amount) < committed:
            raise BudgetError(f"approved budget {amount} is below actual spend plus reservations {from_cents(committed)}")
        if self.policy:
            self.policy.enforce("budget", "change", principal=who, project_id=project_id,
                                resource=f"project:{project_id}", attrs={"revision": current is not None,
                                                                         "approval_id": approval_id})
        with transaction(self.conn):
            if current is not None:
                self.approvals.consume(approval_id, ActionCategory.BUDGET_CHANGE, project_id=project_id,
                                       amount=amount, currency=cur)
            self.conn.execute(
                "INSERT INTO budget_allocations (project_id,amount,currency,approved_by,note,created_at) VALUES (?,?,?,?,?,?)",
                (project_id, amount, cur, who.id, note, utcnow_iso()))
            self.conn.execute("UPDATE projects SET approved_budget=? WHERE id=?", (amount, project_id))
            self._audit(who, "budget.approved" if current is None else "budget.revised", project_id, amount=amount,
                        currency=cur, previous=current["amount"] if current else None, note=note, approval_id=approval_id)
        return self.summary(project_id)

    def allocations(self, project_id: int) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM budget_allocations WHERE project_id=? ORDER BY id", (project_id,))]

    def set_category_limit(self, project_id: int, category: BudgetCategory, amount: float, principal: Principal,
                           note: str = "") -> dict:
        """Cap spending (actual + reserved) in one category. The sum of limits cannot exceed the approved budget."""
        who = self._human(principal, Permission.APPROVE_BUDGET)
        cat, amount = category_of(category), money(amount, allow_zero=True)
        alloc = self._allocation(project_id)
        if alloc is None:
            raise BudgetError("set an approved budget before setting category limits")
        used = self._spent_c(project_id, cat.value) + self._reserved_c(project_id, cat.value)
        if cents(amount) < used:
            raise BudgetError(f"limit {amount} is below what the category already uses ({from_cents(used)})")
        others = sum(cents(r[0]) for r in self.conn.execute(
            """SELECT amount FROM budget_category_limits l WHERE project_id=? AND category<>?
               AND id=(SELECT MAX(id) FROM budget_category_limits WHERE project_id=l.project_id AND category=l.category)""",
            (project_id, cat.value)))
        if others + cents(amount) > cents(alloc["amount"]):
            raise BudgetError("category limits would add up to more than the approved budget")
        with transaction(self.conn):
            self.conn.execute(
                "INSERT INTO budget_category_limits (project_id,category,amount,currency,set_by,note,created_at) VALUES (?,?,?,?,?,?,?)",
                (project_id, cat.value, amount, alloc["currency"], who.id, note, utcnow_iso()))
            self._audit(who, "budget.category_limit_set", project_id, category=cat.value, amount=amount)
        return dict(self._limit(project_id, cat.value))

    def category_limits(self, project_id: int) -> dict[str, float]:
        return {r["category"]: r["amount"] for r in self.conn.execute(
            """SELECT category, amount FROM budget_category_limits l WHERE project_id=?
               AND id=(SELECT MAX(id) FROM budget_category_limits WHERE project_id=l.project_id AND category=l.category)""",
            (project_id,))}

    # ---------------------------------------------------------------- planned
    def add_planned(self, project_id: int, amount: float, category: BudgetCategory = BudgetCategory.OTHER,
                    description: str = "", task_id: Optional[int] = None, actor: Actor = "human",
                    currency: Optional[str] = None) -> BudgetEntry:
        """A PROPOSED cost. It confers no authority and is never counted against the available budget."""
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
                (project_id, task_id, BudgetKind.PLANNED.value, category_of(category).value, amount, cur,
                 description, actor_name(actor), utcnow_iso()))
            self._audit(actor, "budget.planned", project_id, amount=amount, currency=cur,
                        category=category_of(category).value)
        return self.entry(c.lastrowid)

    # ------------------------------------------------------------ reservations
    def reserve(self, project_id: int, amount: float, currency: str, category: BudgetCategory, reference: str,
                approval_id: Optional[int], principal: Principal, note: str = "") -> BudgetReservation:
        """An APPROVED COMMITMENT: consumes a scoped approval and holds the funds until used or released."""
        try:
            return self._reserve(project_id, amount, currency, category, reference, approval_id, principal, note)
        except (StudioOSError, sqlite3.IntegrityError) as e:
            self._record_rejection(project_id, amount, currency, category, reference, principal, f"reservation: {e}")
            if isinstance(e, sqlite3.IntegrityError):
                raise BudgetError(f"reservation rejected by constraints: {e}") from e
            raise

    def _reserve(self, project_id, amount, currency, category, reference, approval_id, principal, note):
        who = self._human(principal, Permission.RECORD_EXPENDITURE)
        if self.policy:
            self.policy.enforce("spending", "reserve", principal=who, project_id=project_id,
                                resource=f"project:{project_id}")
        amount, cur, cat = money(amount), currency_code(currency), category_of(category)
        reference = reference.strip() if isinstance(reference, str) else ""
        if not reference or len(reference) > 120:
            raise BudgetError("a reference (max 120 chars) is required")
        self.tasks.get_project(project_id)
        with transaction(self.conn):
            self._check_headroom(project_id, cat, amount, cur)
            if self.conn.execute("SELECT 1 FROM budget_reservations WHERE project_id=? AND reference=?",
                                 (project_id, reference)).fetchone():
                raise BudgetError(f"duplicate reservation: reference '{reference}' already used")
            self.approvals.consume(approval_id, CATEGORY_GATE[cat], project_id=project_id, amount=amount, currency=cur)
            c = self.conn.execute(
                """INSERT INTO budget_reservations (project_id,category,amount,currency,reference,approval_id,reserved_by,
                   note,created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                (project_id, cat.value, amount, cur, reference, approval_id, who.id, note, utcnow_iso()))
            self._audit(who, "budget.reserved", project_id, amount=amount, currency=cur, category=cat.value,
                        reference=reference, approval_id=approval_id)
        return self.reservation(c.lastrowid)

    def release_reservation(self, reservation_id: int, principal: Principal, reason: str) -> BudgetReservation:
        who = self._human(principal, Permission.RECORD_EXPENDITURE)
        r = self.reservation(reservation_id)
        if r.status != "active":
            raise BudgetError(f"reservation {reservation_id} is already {r.status}")
        if not reason.strip():
            raise ValidationFailed("a reason is required to release a reservation")
        with transaction(self.conn):
            self.conn.execute("UPDATE budget_reservations SET status='released', closed_at=?, closed_by=? WHERE id=?",
                              (utcnow_iso(), who.id, reservation_id))
            self._audit(who, "budget.reservation_released", r.project_id, reservation_id=reservation_id, reason=reason.strip())
        return self.reservation(reservation_id)

    def reservation(self, reservation_id: int) -> BudgetReservation:
        row = self.conn.execute("SELECT * FROM budget_reservations WHERE id=?", (reservation_id,)).fetchone()
        if row is None:
            raise BudgetError(f"reservation {reservation_id} not found")
        return BudgetReservation(**dict(row))

    def reservations(self, project_id: int, status: Optional[str] = None) -> list[BudgetReservation]:
        q, a = "SELECT id FROM budget_reservations WHERE project_id=?", [project_id]
        if status:
            q, a = q + " AND status=?", [*a, status]
        return [self.reservation(r[0]) for r in self.conn.execute(q + " ORDER BY id", a)]

    # ----------------------------------------------------------------- actual
    def add_actual(self, project_id: int, amount: float, currency: str, category: BudgetCategory,
                   reference: str, approval_id: Optional[int], principal: Principal,
                   description: str = "", task_id: Optional[int] = None,
                   reservation_id: Optional[int] = None) -> BudgetEntry:
        """Record real expenditure, either against a fresh approval or by consuming an active reservation
        (whose approval was consumed when it was made). Every rejection is itself recorded."""
        try:
            return self._add_actual(project_id, amount, currency, category, reference, approval_id,
                                    principal, description, task_id, reservation_id)
        except (StudioOSError, sqlite3.IntegrityError) as e:
            self._record_rejection(project_id, amount, currency, category, reference, principal, str(e))
            if isinstance(e, sqlite3.IntegrityError):
                raise BudgetError(f"expenditure rejected by ledger constraints: {e}") from e
            raise

    def _add_actual(self, project_id, amount, currency, category, reference, approval_id, principal,
                    description, task_id, reservation_id) -> BudgetEntry:
        who = self._human(principal, Permission.RECORD_EXPENDITURE)
        if self.policy:
            self.policy.enforce("spending", "record", principal=who, project_id=project_id,
                                resource=f"project:{project_id}")
        amount = money(amount)
        cur, cat = currency_code(currency), category_of(category)
        reference = (reference or "").strip() if isinstance(reference, str) else ""
        if not reference or len(reference) > 120:
            raise BudgetError("a reference (invoice/receipt id, max 120 chars) is required")
        if len(description) > 2000:
            raise ValidationFailed("description too long")
        self.tasks.get_project(project_id)
        if task_id is not None:
            self.tasks.get_task(task_id)
        with transaction(self.conn):                       # BEGIN IMMEDIATE: no concurrent overspend
            res = None
            if reservation_id is not None:
                res = self.reservation(reservation_id)
                if res.project_id != project_id or res.status != "active":
                    raise BudgetError("reservation does not belong to this project or is not active")
                if res.category != cat or res.currency != cur:
                    raise BudgetError("reservation category/currency does not match the expenditure")
                if cents(amount) > cents(res.amount):
                    raise BudgetError(f"expenditure {amount} exceeds the reservation ({res.amount})")
                if not self.approvals.is_valid_gate(res.approval_id, CATEGORY_GATE[cat]):
                    raise ApprovalRequired(f"the approval behind reservation {reservation_id} was revoked")
                approval_used = res.approval_id
            else:
                approval_used = approval_id
            self._check_headroom(project_id, cat, amount, cur, exclude_reservation=reservation_id)
            if self.conn.execute("SELECT 1 FROM budget_entries WHERE project_id=? AND kind='actual' AND reference=?",
                                 (project_id, reference)).fetchone():
                raise BudgetError(f"duplicate expenditure: reference '{reference}' is already recorded")
            if res is None:
                self.approvals.consume(approval_id, CATEGORY_GATE[cat], project_id=project_id, amount=amount, currency=cur)
            c = self.conn.execute(
                """INSERT INTO budget_entries (project_id,task_id,kind,category,amount,currency,reference,
                   description,approval_id,reservation_id,recorded_by,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (project_id, task_id, BudgetKind.ACTUAL.value, cat.value, amount, cur, reference, description,
                 approval_used, reservation_id, who.id, utcnow_iso()))
            if res is not None:
                self.conn.execute("UPDATE budget_reservations SET status='consumed', closed_at=?, closed_by=? WHERE id=?",
                                  (utcnow_iso(), who.id, reservation_id))
            self._audit(who, "budget.actual_recorded", project_id, amount=amount, currency=cur, category=cat.value,
                        reference=reference, approval_id=approval_used, reservation_id=reservation_id)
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
                        "budget.expenditure_rejected", project_id if isinstance(project_id, int) else "?", result="denied",
                        reason=reason[:300], amount=num(amount), currency=currency, reference=reference)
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
        totals = {r["kind"]: int(r["t"]) for r in self.conn.execute(
            f"SELECT kind, {_SUM_CENTS} AS t FROM budget_entries WHERE project_id=? GROUP BY kind", (project_id,))}
        by_cat = {r["category"]: from_cents(r["t"]) for r in self.conn.execute(
            f"SELECT category, {_SUM_CENTS} AS t FROM budget_entries WHERE project_id=? AND kind='actual' "
            "GROUP BY category", (project_id,))}
        actual_c, planned_c = totals.get("actual", 0), totals.get("planned", 0)
        reserved_c = self._reserved_c(project_id)
        approved_c = cents(alloc["amount"]) if alloc else None
        allocated_c = sum(cents(v) for v in self.category_limits(project_id).values())
        return BudgetSummary(
            project_id=project_id, currency=alloc["currency"] if alloc else None,
            approved=None if approved_c is None else from_cents(approved_c), reserved=from_cents(reserved_c),
            available=None if approved_c is None else from_cents(approved_c - actual_c - reserved_c),
            allocated=from_cents(allocated_c), planned=from_cents(planned_c), actual=from_cents(actual_c),
            remaining=None if approved_c is None else from_cents(approved_c - actual_c),
            by_category=by_cat, over_budget=approved_c is not None and actual_c > approved_c,
            planned_exceeds_approved=approved_c is not None and planned_c > approved_c)

    def report(self, project_id: int) -> dict[str, Any]:
        """Budget report: totals, per-category limit/planned/reserved/actual, revisions, and rejected attempts."""
        s = self.summary(project_id)
        limits = self.category_limits(project_id)
        cats = set(limits) | {e.category.value for e in self.entries(project_id)} | \
            {r.category.value for r in self.reservations(project_id)}
        rows = {}
        for c in sorted(cats):
            planned = from_cents(self.conn.execute(
                f"SELECT {_SUM_CENTS} FROM budget_entries WHERE project_id=? AND kind='planned' AND category=?",
                (project_id, c)).fetchone()[0])
            rows[c] = {"limit": limits.get(c), "planned": planned, "reserved": self._reserved(project_id, c),
                       "actual": self._spent(project_id, c)}
        return {"project_id": project_id, "currency": s.currency, "approved": s.approved, "allocated_to_categories": s.allocated,
                "planned": s.planned, "reserved": s.reserved, "actual": s.actual, "remaining": s.remaining,
                "available": s.available, "over_budget": s.over_budget, "categories": rows,
                "revisions": len(self.allocations(project_id)), "rejected_attempts": len(self.rejections(project_id)),
                "ledger_entries": len([e for e in self.entries(project_id) if e.kind == BudgetKind.ACTUAL])}
