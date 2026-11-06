"""Phase 9: exact (integer minor unit) money arithmetic, database money guards, reservation and approval lifecycle."""
import random
import sqlite3
from decimal import Decimal

import pytest

from studioos.core.exceptions import ApprovalRequired, BudgetError
from studioos.core.models import ActionCategory as AC, BudgetCategory as BC
from studioos.core.exceptions import ValidationFailed
from studioos.core.money import from_minor, to_float, to_minor
from tests.security.test_budget_controls import spend_approval


@pytest.fixture
def fin(orch):
    proj = orch.tasks.create_project("Money")
    orch.budget.set_approved_budget(proj.id, 10, orch.people.owner)           # 10.00 USD
    return orch, proj


def reserve(o, pid, amount, ref, cat=BC.ASSET):
    ap = spend_approval(o, pid, amount)
    return o.budget.reserve(pid, amount, "USD", cat, ref, ap, o.people.approver)


# ------------------------------------------------------------------ exact arithmetic
def test_minor_unit_helpers_are_exact():
    usd = lambda v: to_minor(v, "USD")
    assert usd(0.1) == 10 and usd("1234567.89") == 123456789
    assert usd(Decimal("0.07")) == 7 and to_float(7, "USD") == 0.07 and to_float(usd(9999999.99), "USD") == 9999999.99
    assert from_minor(7, "USD") == Decimal("0.07")
    assert sum(usd(0.1) for _ in range(1000)) == 10_000                         # 1000 x 0.10 = 100.00; floats would drift
    acc = 0.0
    for _ in range(1000):
        acc += 0.1
    assert acc != 100.0                                                         # the very trap the integer path avoids


def test_a_hundred_cent_sized_reservations_fill_the_budget_exactly(fin):
    o, p = fin
    for i in range(100):
        reserve(o, p.id, 0.1, f"r{i}")                                          # 100 x 0.10 = exactly 10.00
    s = o.budget.summary(p.id)
    assert s.reserved == 10.0 and s.available == 0.0 and s.over_budget is False
    with pytest.raises(BudgetError, match="exceed the approved budget"):
        reserve(o, p.id, 0.01, "one-cent-too-many")                              # not even a cent more
    assert len(o.budget.reservations(p.id, "active")) == 100


def test_headroom_matches_a_decimal_reference_for_random_sequences(orch):
    rng = random.Random(9)
    proj = orch.tasks.create_project("Random")
    orch.budget.set_approved_budget(proj.id, 500, orch.people.owner)
    expected = Decimal("0")
    for i in range(60):
        amount = Decimal(rng.randint(1, 4000)) / 100
        ap = spend_approval(orch, proj.id, float(amount))
        try:
            orch.budget.reserve(proj.id, float(amount), "USD", BC.ASSET, f"rnd{i}", ap, orch.people.approver)
            expected += amount
            assert expected <= Decimal("500")
        except BudgetError:
            assert expected + amount > Decimal("500")                            # refused exactly when it would not fit
        s = orch.budget.summary(proj.id)
        assert Decimal(str(s.reserved)) == expected and Decimal(str(s.available)) == Decimal("500") - expected


def test_category_limits_and_revisions_compare_in_minor_units(fin):
    o, p = fin
    o.budget.set_category_limit(p.id, BC.ASSET, 0.3, o.people.owner)
    reserve(o, p.id, 0.1, "a1")
    reserve(o, p.id, 0.2, "a2")                                                  # 0.1 + 0.2 == 0.3 exactly
    with pytest.raises(BudgetError, match="category limit"):
        reserve(o, p.id, 0.01, "a3")
    with pytest.raises(BudgetError, match="below"):
        o.budget.set_category_limit(p.id, BC.ASSET, 0.29, o.people.owner)
    with pytest.raises(BudgetError, match="below actual spend plus reservations"):
        o.budget.set_approved_budget(p.id, 0.29, o.people.owner)


def test_scoped_approvals_compare_amounts_exactly(orch):
    proj = orch.tasks.create_project("Scoped")
    orch.budget.set_approved_budget(proj.id, 100, orch.people.owner)
    ap = spend_approval(orch, proj.id, 0.3)
    with pytest.raises(ApprovalRequired, match="exceeds what approval"):
        orch.budget.reserve(proj.id, 0.31, "USD", BC.ASSET, "over", ap, orch.people.approver)
    assert orch.budget.reserve(proj.id, 0.3, "USD", BC.ASSET, "exact", ap, orch.people.approver).amount == 0.3


# ------------------------------------------------------------------ validation of inputs
@pytest.mark.parametrize("bad", [-1, 0, -0.01, 10_000_000.01, 1.005, 0.001, float("nan"), float("inf"), True, None, [1], "abc", "1e400"])
def test_invalid_amounts_are_refused(bad):
    with pytest.raises(ValidationFailed):
        to_minor(bad, "USD")


def test_no_payment_processing_exists_and_the_ledger_is_immutable(fin):
    o, p = fin
    assert not hasattr(o.budget, "pay") and not hasattr(o.budget, "mark_paid")
    reserve(o, p.id, 1, "imm1")
    for sql in ("UPDATE budget_reservations SET amount_minor=9999", "DELETE FROM budget_reservations",
                "UPDATE budget_allocations SET amount_minor=1", "DELETE FROM budget_allocations"):
        with pytest.raises(sqlite3.DatabaseError):
            o.conn.execute(sql)


# ------------------------------------------------------------------ database guards (direct writes)
@pytest.mark.parametrize("amount", [-1, 0.5, 12.5, 10_000_000_001, 10**12, "abc"])         # minor units: whole, 0..10,000,000,000
def test_the_database_refuses_malformed_money_even_without_the_service(fin, amount):
    o, p = fin
    now = "2026-01-01T00:00:00+00:00"
    with pytest.raises(sqlite3.DatabaseError):
        o.conn.execute("INSERT INTO budget_entries (project_id,kind,category,amount_minor,currency,reference,description,recorded_by,created_at) "
                       "VALUES (?,?,?,?,?,?,?,?,?)", (p.id, "planned", "asset", amount, "USD", "", "", "x", now))
    with pytest.raises(sqlite3.DatabaseError):
        o.conn.execute("INSERT INTO budget_allocations (project_id,amount_minor,currency,approved_by,note,created_at) VALUES (?,?,?,?,?,?)",
                       (p.id, amount, "USD", "x", "", now))
    with pytest.raises(sqlite3.DatabaseError):
        o.conn.execute("INSERT INTO budget_category_limits (project_id,category,amount_minor,currency,set_by,note,created_at) "
                       "VALUES (?,?,?,?,?,?,?)", (p.id, "asset", amount, "USD", "x", "", now))


def test_whole_minor_amounts_pass_the_database_guard(fin):
    o, p = fin
    o.conn.execute("INSERT INTO budget_entries (project_id,kind,category,amount_minor,currency,reference,description,recorded_by,created_at) "
                   "VALUES (?,?,?,?,?,?,?,?,?)", (p.id, "planned", "asset", 10, "USD", "", "", "x", "2026-01-01T00:00:00+00:00"))
    assert o.budget.summary(p.id).planned == 0.1


# ------------------------------------------------------------------ reservations and spending lifecycle
def test_duplicate_reservations_and_reuse_of_consumed_or_released_reservations_are_refused(fin):
    o, p = fin
    first = reserve(o, p.id, 2, "dup-1")
    with pytest.raises(BudgetError, match="duplicate reservation"):
        reserve(o, p.id, 2, "dup-1")
    spent = o.budget.add_actual(p.id, 2, "USD", BC.ASSET, "inv-1", None, o.people.approver, reservation_id=first.id)
    assert spent.amount == 2.0
    with pytest.raises(BudgetError, match="not active"):
        o.budget.add_actual(p.id, 2, "USD", BC.ASSET, "inv-2", None, o.people.approver, reservation_id=first.id)
    second = reserve(o, p.id, 1, "rel-1")
    o.budget.release_reservation(second.id, o.people.approver, "not needed")
    with pytest.raises(BudgetError, match="not active"):
        o.budget.add_actual(p.id, 1, "USD", BC.ASSET, "inv-3", None, o.people.approver, reservation_id=second.id)
    with pytest.raises(BudgetError):
        o.budget.release_reservation(second.id, o.people.approver, "twice")
    assert o.budget.summary(p.id).actual == 2.0 and o.budget.summary(p.id).reserved == 0.0


def test_spending_needs_a_valid_scoped_approval_that_can_be_used_once(fin):
    o, p = fin
    with pytest.raises(ApprovalRequired):
        o.budget.add_actual(p.id, 1, "USD", BC.ASSET, "no-approval", None, o.people.approver)
    ap = spend_approval(o, p.id, 1)
    o.budget.add_actual(p.id, 1, "USD", BC.ASSET, "once", ap, o.people.approver)
    with pytest.raises(ApprovalRequired, match="already used"):
        o.budget.add_actual(p.id, 1, "USD", BC.ASSET, "twice", ap, o.people.approver)
    pending = spend_approval(o, p.id, 1, decide=False)
    with pytest.raises(ApprovalRequired):
        o.budget.add_actual(p.id, 1, "USD", BC.ASSET, "pending", pending, o.people.approver)
    other = o.tasks.create_project("Other budget")
    o.budget.set_approved_budget(other.id, 10, o.people.owner)
    foreign = spend_approval(o, other.id, 1)
    with pytest.raises(ApprovalRequired, match="different project"):
        o.budget.add_actual(p.id, 1, "USD", BC.ASSET, "foreign", foreign, o.people.approver)


def test_budget_history_overrun_flags_and_rejections_are_visible(fin):
    o, p = fin
    o.budget.set_approved_budget(p.id, 12, o.people.owner, note="revision up", approval_id=_budget_change(o, p.id, 12))
    assert [a["amount"] for a in o.budget.allocations(p.id)] == [10.0, 12.0]
    with pytest.raises(BudgetError):
        reserve(o, p.id, 13, "too-big")
    assert o.budget.rejections(p.id) and o.budget.report(p.id)["rejected_attempts"] >= 1
    assert o.budget.report(p.id)["over_budget"] is False and o.budget.report(p.id)["revisions"] == 2


def _budget_change(o, pid, amount):
    ap = o.approvals.request(AC.BUDGET_CHANGE, "revise", "agent:project_manager", project_id=pid, max_amount=amount,
                             currency="USD", details="scope grew after the vertical slice", evidence=["ticket-142"])
    o.approvals.decide(ap.id, True, o.people.approver)
    return ap.id
