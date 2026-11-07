"""Critical issue D: actual expenditure cannot bypass governance."""
import sqlite3

import pytest

from studioos.core.exceptions import (ApprovalRequired, AuthenticationError, BudgetError,
                                      PermissionDenied)
from studioos.core.models import ActionCategory as AC, BudgetCategory as BC


@pytest.fixture
def fin(orch):
    proj = orch.tasks.create_project("Money")
    orch.budget.set_approved_budget(proj.id, 100, orch.people.owner)
    return orch, proj


def spend_approval(o, project_id, max_amount, cat=AC.PURCHASE, currency="USD", decide=True):
    ap = o.approvals.request(cat, "asset pack", "agent:asset_creator", project_id=project_id,
                             max_amount=max_amount, currency=currency)
    if decide:
        o.approvals.decide(ap.id, True, o.people.approver)
    return ap.id


def actual(o, pid, amount, ref, approval, **kw):
    kw.setdefault("currency", "USD")
    kw.setdefault("category", BC.ASSET)
    return o.budget.add_actual(pid, amount, reference=ref, approval_id=approval, principal=o.people.approver, **kw)


def ledger(o, pid):
    return [e for e in o.budget.entries(pid) if e.kind.value == "actual"]


# ------------------------------------------------------------------ the original bypass
def test_paid_false_bypass_no_longer_exists(fin):
    o, p = fin
    with pytest.raises(TypeError):                                       # the parameter is gone
        o.budget.add_actual(p.id, 5000, "cloud bill", BC.API, paid=False)
    with pytest.raises(TypeError):
        o.budget.add_actual(p.id, 50, paid=False, principal=o.people.owner)
    assert ledger(o, p.id) == []


def test_non_financial_usage_is_separate_and_cannot_move_money(fin):
    o, p = fin
    rec = o.budget.add_usage_record(p.id, "internal_time", 12.5, "hours", "design work", actor="agent:game_designer")
    assert rec["quantity"] == 12.5 and o.budget.usage_records(p.id)[0]["unit"] == "hours"
    s = o.budget.summary(p.id)
    assert (s.actual, s.planned, s.remaining) == (0.0, 0.0, 100.0)
    for bad in (dict(kind=" ", quantity=1, unit="h"), dict(kind="k", quantity=-1, unit="h"),
                dict(kind="k", quantity=float("nan"), unit="h"), dict(kind="k", quantity=True, unit="h")):
        with pytest.raises(Exception):
            o.budget.add_usage_record(p.id, **bad)


def test_ledger_has_no_free_form_spend_method(fin):
    o, _ = fin
    public = [n for n in dir(o.budget) if not n.startswith("_")]
    assert "add_actual" in public and not any("unchecked" in n or "force" in n for n in public)


# ------------------------------------------------------------------ authorization chain
def test_spending_without_an_approved_budget(orch):
    p = orch.tasks.create_project("NoBudget")
    ap = spend_approval(orch, p.id, 50)
    with pytest.raises(BudgetError, match="no approved budget"):
        actual(orch, p.id, 10, "inv-1", ap)
    assert ledger(orch, p.id) == [] and not orch.approvals.get(ap).consumed


def test_spending_without_valid_approval(fin):
    o, p = fin
    cases = {
        "none": (None, ApprovalRequired, "required"),
        "nonexistent": (999, ApprovalRequired, "does not exist"),
        "pending": (spend_approval(o, p.id, 50, decide=False), ApprovalRequired, "pending"),
        "wrong category": (spend_approval(o, p.id, 50, AC.PAID_SUBSCRIPTION), ApprovalRequired, "paid_subscription"),
        "too small": (spend_approval(o, p.id, 5), ApprovalRequired, "exceeds"),
        "wrong currency": (spend_approval(o, p.id, 50, currency="EUR"), ApprovalRequired, "EUR"),
    }
    other = o.tasks.create_project("Other")
    cases["other project"] = (spend_approval(o, other.id, 50), ApprovalRequired, "different project")
    non_spend = o.approvals.request(AC.DESTRUCTIVE_OP, "x", "agent:x")
    o.approvals.decide(non_spend.id, True, o.people.owner)
    cases["non-spend approval"] = (non_spend.id, ApprovalRequired, "purchase")
    rej = o.approvals.request(AC.PURCHASE, "x", "agent:x", project_id=p.id, max_amount=50, currency="USD")
    o.approvals.decide(rej.id, False, o.people.owner)
    cases["rejected"] = (rej.id, ApprovalRequired, "rejected")
    revoked = spend_approval(o, p.id, 50)
    o.approvals.revoke(revoked, o.people.owner, "withdrawn")
    cases["revoked"] = (revoked, ApprovalRequired, "revoked")
    for label, (aid, exc, msg) in cases.items():
        with pytest.raises(exc, match=msg):
            actual(o, p.id, 10, f"ref-{label}", aid)
    assert ledger(o, p.id) == []
    assert len(o.budget.rejections(p.id)) == len(cases)


def test_only_authorized_humans_can_record_expenditure(fin):
    o, p = fin
    ap = spend_approval(o, p.id, 50)
    for who in ("Vidhya", "agent:asset_creator", o.agent_principal("asset_creator"),
                o.identity.issue_system("billing"), o.people.operator, o.people.viewer):
        with pytest.raises(PermissionDenied):
            o.budget.add_actual(p.id, 10, "USD", BC.ASSET, "inv", ap, who)
    assert ledger(o, p.id) == [] and not o.approvals.get(ap).consumed
    assert actual(o, p.id, 10, "inv", ap).recorded_by == "Alice Approver"


def test_successful_expenditure_has_every_required_field_and_audit(fin):
    o, p = fin
    ap = spend_approval(o, p.id, 40, AC.PAID_SUBSCRIPTION)
    e = actual(o, p.id, 29.99, "INV-2026-001", ap, category=BC.SUBSCRIPTION, description="tool sub")
    assert (e.amount, e.currency, e.project_id, e.category, e.reference, e.approval_id, e.kind.value) == (
        29.99, "USD", p.id, BC.SUBSCRIPTION, "INV-2026-001", ap, "actual")
    assert o.approvals.get(ap).consumed
    a = o.audit.query(action_prefix="budget.actual_recorded")[0]
    assert a.actor == "Alice Approver" and a.actor_verified and a.details["reference"] == "INV-2026-001"
    s = o.budget.summary(p.id)
    assert (s.approved, s.actual, s.remaining, s.currency) == (100.0, 29.99, 70.01, "USD")
    assert s.by_category == {"subscription": 29.99}


# ------------------------------------------------------------------ overspend / duplicates / validation
def test_overspending_is_prevented_exactly(fin):
    o, p = fin
    actual(o, p.id, 60, "a", spend_approval(o, p.id, 60))
    with pytest.raises(BudgetError, match="exceed"):
        actual(o, p.id, 40.01, "b", spend_approval(o, p.id, 41))
    actual(o, p.id, 40, "c", spend_approval(o, p.id, 40))                 # exactly the remainder is fine
    with pytest.raises(BudgetError, match="exceed"):
        actual(o, p.id, 0.01, "d", spend_approval(o, p.id, 1))
    s = o.budget.summary(p.id)
    assert (s.actual, s.remaining, s.over_budget) == (100.0, 0.0, False)


def test_decimal_amounts_do_not_drift(orch):
    p = orch.tasks.create_project("Cents")
    orch.budget.set_approved_budget(p.id, 0.30, orch.people.owner)
    for i in range(3):
        actual(orch, p.id, 0.10, f"c{i}", spend_approval(orch, p.id, 0.10))
    with pytest.raises(BudgetError, match="exceed"):
        actual(orch, p.id, 0.10, "c3", spend_approval(orch, p.id, 0.10))
    assert orch.budget.summary(p.id).actual == 0.30


def test_duplicate_expenditure_is_rejected_and_its_approval_not_burned(fin):
    o, p = fin
    actual(o, p.id, 10, "INV-1", spend_approval(o, p.id, 10))
    again = spend_approval(o, p.id, 10)
    with pytest.raises(BudgetError, match="duplicate"):
        actual(o, p.id, 10, "INV-1", again)
    assert not o.approvals.get(again).consumed and len(ledger(o, p.id)) == 1
    used = ledger(o, p.id)[0].approval_id
    with pytest.raises(ApprovalRequired, match="already used"):           # reused approval, new reference
        actual(o, p.id, 10, "INV-2", used)
    assert len(ledger(o, p.id)) == 1


@pytest.mark.parametrize("amount", [0, -5, -0.01, float("nan"), float("inf"), True, "abc", None, 1.005,
                                    10 ** 9, [5], {"a": 1}])
def test_invalid_amounts(fin, amount):
    o, p = fin
    ap = spend_approval(o, p.id, 50)
    with pytest.raises(BudgetError):
        actual(o, p.id, amount, "ref", ap)
    assert ledger(o, p.id) == [] and not o.approvals.get(ap).consumed


@pytest.mark.parametrize("currency", ["", "usd", "XXX", "US", "USDD", None, 5, "EUR"])
def test_invalid_or_mismatched_currency(fin, currency):
    o, p = fin                                                            # project budget is USD
    ap = spend_approval(o, p.id, 50)
    with pytest.raises(BudgetError):
        actual(o, p.id, 10, "ref", ap, currency=currency)
    assert ledger(o, p.id) == []


@pytest.mark.parametrize("reference", ["", "   ", None, "x" * 121])
def test_reference_is_mandatory(fin, reference):
    o, p = fin
    with pytest.raises(BudgetError, match="reference"):
        actual(o, p.id, 10, reference, spend_approval(o, p.id, 50))


def test_unknown_category_and_unknown_project(fin):
    o, p = fin
    with pytest.raises(BudgetError, match="category"):
        actual(o, p.id, 10, "r", spend_approval(o, p.id, 50), category="gambling")
    with pytest.raises(Exception):
        actual(o, 9999, 10, "r", spend_approval(o, p.id, 50))


# ------------------------------------------------------------------ rejected attempts are recorded
def test_rejected_attempts_are_recorded_with_audit(fin):
    o, p = fin
    with pytest.raises(BudgetError):
        actual(o, p.id, 500, "big", spend_approval(o, p.id, 500))
    with pytest.raises(PermissionDenied):
        o.budget.add_actual(p.id, 10, "USD", BC.ASSET, "evil", None, "agent:asset_creator")
    rows = o.budget.rejections(p.id)
    assert [(r["attempted_amount"], r["reference"]) for r in rows] == [("500", "big"), ("10", "evil")]
    assert "exceed" in rows[0]["reason"] and rows[1]["attempted_by"] == "agent:asset_creator"
    aud = o.audit.query(action_prefix="budget.expenditure_rejected")
    assert len(aud) == 2 and ledger(o, p.id) == []
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        o.conn.execute("DELETE FROM budget_rejections")


# ------------------------------------------------------------------ transactional consistency
def test_failure_after_consume_rolls_everything_back(fin, monkeypatch):
    o, p = fin
    ap = spend_approval(o, p.id, 50)
    real = o.audit.log

    def boom(actor, action, *a, **k):
        if action == "budget.actual_recorded":
            raise RuntimeError("audit store down")
        return real(actor, action, *a, **k)

    monkeypatch.setattr(o.audit, "log", boom)
    with pytest.raises(RuntimeError):
        actual(o, p.id, 10, "atomic", ap)
    monkeypatch.undo()
    assert ledger(o, p.id) == [] and not o.approvals.get(ap).consumed        # no half-recorded spend
    assert actual(o, p.id, 10, "atomic", ap).reference == "atomic"           # and it is retryable


# ------------------------------------------------------------------ unauthorized modification
def test_budget_approval_needs_authority_and_never_goes_below_spend(fin):
    o, p = fin
    for who in ("Vidhya", "agent:ceo_studio_director", o.agent_principal("ceo_studio_director"),
                o.people.operator, o.people.viewer):
        with pytest.raises(PermissionDenied):
            o.budget.set_approved_budget(p.id, 1_000_000, who)
    assert o.budget.summary(p.id).approved == 100.0
    actual(o, p.id, 70, "a", spend_approval(o, p.id, 70))
    with pytest.raises(BudgetError, match="below actual"):
        o.budget.set_approved_budget(p.id, 50, o.people.approver)
    with pytest.raises(ApprovalRequired, match="budget_change"):               # a revision needs its own approval
        o.budget.set_approved_budget(p.id, 150, o.people.approver)
    change = o.approvals.request(AC.BUDGET_CHANGE, "raise budget", "agent:ceo_studio_director", project_id=p.id,
                                 max_amount=150, currency="USD", details="scope grew", evidence=["design doc v2"])
    o.approvals.decide(change.id, True, o.people.approver)
    assert o.budget.set_approved_budget(p.id, 150, o.people.approver, approval_id=change.id).remaining == 80.0
    hist = o.budget.allocations(p.id)
    assert [(a["amount"], a["approved_by"]) for a in hist] == [(100.0, "Vidhya"), (150.0, "Alice Approver")]
    assert o.audit.query(action_prefix="budget.revised")[0].details["previous"] == 100.0


def test_currency_cannot_change_once_records_exist(fin):
    o, p = fin
    o.budget.add_planned(p.id, 10, BC.ASSET)
    with pytest.raises(BudgetError, match="cannot change"):
        o.budget.set_approved_budget(p.id, 100, o.people.owner, currency="EUR")
    with pytest.raises(BudgetError, match="USD"):
        o.budget.add_planned(p.id, 5, currency="EUR")
    fresh = o.tasks.create_project("EuroProject")
    assert o.budget.set_approved_budget(fresh.id, 80, o.people.owner, currency="EUR").currency == "EUR"
    actual(o, fresh.id, 20, "e1", spend_approval(o, fresh.id, 20, currency="EUR"), currency="EUR")


def test_database_blocks_direct_tampering(fin):
    o, p = fin
    e = actual(o, p.id, 10, "keep", spend_approval(o, p.id, 10))
    c = o.conn
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        c.execute("UPDATE budget_entries SET amount_minor=1 WHERE id=?", (e.id,))
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        c.execute("DELETE FROM budget_entries WHERE id=?", (e.id,))
    with pytest.raises(sqlite3.DatabaseError, match="allocation"):
        c.execute("UPDATE projects SET approved_budget_minor=100000000 WHERE id=?", (p.id,))
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        c.execute("UPDATE budget_allocations SET amount_minor=100000000")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        c.execute("DELETE FROM budget_allocations")
    for sql in ("INSERT INTO budget_entries (project_id,kind,amount_minor,created_at) VALUES (?,'actual',5000,'t')",
                "INSERT INTO budget_entries (project_id,kind,amount_minor,approval_id,reference,created_at) "
                "VALUES (?,'actual',0,1,'r','t')",
                "INSERT INTO budget_entries (project_id,kind,amount_minor,approval_id,created_at) VALUES (?,'actual',500,1,'t')"):
        with pytest.raises(sqlite3.DatabaseError, match="actual expenditure needs"):
            c.execute(sql, (p.id,))
    assert o.budget.summary(p.id).actual == 10.0 and o.budget.summary(p.id).approved == 100.0


def test_planned_spend_needs_no_approval_but_never_counts_as_actual(fin):
    o, p = fin
    o.budget.add_planned(p.id, 500, BC.ASSET, "wish list", actor="agent:art_director")
    s = o.budget.summary(p.id)
    assert (s.planned, s.actual, s.remaining, s.planned_exceeds_approved, s.over_budget) == (500.0, 0.0, 100.0, True, False)
    for bad in (-1, float("nan"), 0):
        with pytest.raises(BudgetError):
            o.budget.add_planned(p.id, bad)
