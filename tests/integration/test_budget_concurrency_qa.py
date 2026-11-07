"""QA: the budget ledger must stay correct under concurrent callers (no overspend, single-use approvals, no approval bypass)."""
import pytest

from studioos.core.models import ActionCategory, BudgetCategory
from tests.integration.test_concurrency_qa import run_parallel

CAT = BudgetCategory.TESTING                              # gate: PURCHASE


@pytest.fixture
def bw(orch):
    o = orch
    op, appr, owner = o.people.operator, o.people.approver, o.people.owner
    proj = o.projects.create_project("BudgetRace", "d", op)
    for who in ("Alice Approver", "Vidhya"):
        o.access.add_member(proj.id, who, "admin", op)

    def approval(amount=1000, category=ActionCategory.PURCHASE):
        a = o.approvals.request(category, "spend", op, project_id=proj.id, max_amount=amount, currency="USD")
        o.approvals.decide(a.id, True, appr, "ok")
        return a.id
    return o, proj, approval


def count(res, kind):
    return [r[0] for r in res].count(kind)


def test_concurrent_spend_never_exceeds_the_approved_budget(bw):
    o, proj, approval = bw
    o.budget.set_approved_budget(proj.id, 1000, o.people.approver)
    ids = [approval() for _ in range(8)]
    res = run_parallel([lambda i=i, a=a: o.budget.add_actual(proj.id, 400, "USD", CAT, f"inv-{i}", a, o.people.approver)
                        for i, a in enumerate(ids)])
    assert count(res, "CRASH") == 0, res
    assert count(res, "ok") == 2, res                                               # 2 x 400 fits in 1000, a 3rd does not
    assert o.budget.summary(proj.id).actual <= 1000


def test_one_approval_cannot_fund_two_concurrent_expenditures(bw):
    o, proj, approval = bw
    o.budget.set_approved_budget(proj.id, 5000, o.people.approver)
    a = approval(500)
    res = run_parallel([lambda i=i: o.budget.add_actual(proj.id, 100, "USD", CAT, f"one-{i}", a, o.people.approver) for i in range(6)])
    assert count(res, "CRASH") == 0, res
    assert count(res, "ok") == 1, res
    assert len(o.budget.entries(proj.id)) == 1


def test_the_same_reference_is_recorded_once(bw):
    o, proj, approval = bw
    o.budget.set_approved_budget(proj.id, 5000, o.people.approver)
    ids = [approval() for _ in range(6)]
    res = run_parallel([lambda a=a: o.budget.add_actual(proj.id, 10, "USD", CAT, "same-invoice", a, o.people.approver) for a in ids])
    assert count(res, "CRASH") == 0, res
    assert count(res, "ok") == 1, res
    assert len([e for e in o.budget.entries(proj.id) if e.reference == "same-invoice"]) == 1


def test_concurrent_reservations_respect_headroom(bw):
    o, proj, approval = bw
    o.budget.set_approved_budget(proj.id, 1000, o.people.approver)
    ids = [approval() for _ in range(6)]
    res = run_parallel([lambda i=i, a=a: o.budget.reserve(proj.id, 400, "USD", CAT, f"res-{i}", a, o.people.approver)
                        for i, a in enumerate(ids)])
    assert count(res, "CRASH") == 0, res
    assert count(res, "ok") == 2, res
    assert len(o.budget.reservations(proj.id, "active")) == 2


def test_a_reservation_is_released_once(bw):
    o, proj, approval = bw
    o.budget.set_approved_budget(proj.id, 1000, o.people.approver)
    r = o.budget.reserve(proj.id, 100, "USD", CAT, "r1", approval(), o.people.approver)
    res = run_parallel([lambda: o.budget.release_reservation(r.id, o.people.approver, "no longer needed") for _ in range(6)])
    assert count(res, "CRASH") == 0, res
    assert count(res, "ok") == 1, res
    released = [e for e in o.audit.query() if e.action == "budget.reservation_released"] if hasattr(o.audit, "query") else None
    if released is not None:
        assert len(released) == 1


def test_release_and_spend_cannot_both_win_a_reservation(bw):
    o, proj, approval = bw
    o.budget.set_approved_budget(proj.id, 1000, o.people.approver)
    r = o.budget.reserve(proj.id, 100, "USD", CAT, "r2", approval(), o.people.approver)
    res = run_parallel([lambda: o.budget.release_reservation(r.id, o.people.approver, "changed mind"),
                        lambda: o.budget.add_actual(proj.id, 100, "USD", CAT, "inv-r2", None, o.people.approver, reservation_id=r.id)])
    assert count(res, "CRASH") == 0, res
    final = o.budget.reservation(r.id).status
    spent = [e for e in o.budget.entries(proj.id) if e.reference == "inv-r2"]
    assert (final == "consumed") == bool(spent), f"reservation is {final} but spend rows={len(spent)}: money and reservation disagree"
    assert final in ("consumed", "released")


def test_concurrent_first_budgets_cannot_bypass_the_revision_approval(bw):
    o, proj, approval = bw
    res = run_parallel([lambda i=i: o.budget.set_approved_budget(proj.id, 1000 + i, o.people.approver) for i in range(6)])
    assert count(res, "CRASH") == 0, res
    assert count(res, "ok") == 1, res                                               # the rest are REVISIONS and need an approval
    assert len(o.budget.allocations(proj.id)) == 1


def test_concurrent_category_limits_cannot_add_up_to_more_than_the_budget(bw):
    o, proj, approval = bw
    o.budget.set_approved_budget(proj.id, 1000, o.people.approver)
    cats = [BudgetCategory.TESTING, BudgetCategory.PUBLISHING, BudgetCategory.INFRASTRUCTURE, BudgetCategory.AUDIO]
    res = run_parallel([lambda c=c: o.budget.set_category_limit(proj.id, c, 600, o.people.approver) for c in cats])
    assert count(res, "CRASH") == 0, res
    assert count(res, "ok") == 1, res                                               # 2 x 600 > 1000
    assert sum(v for v in o.budget.category_limits(proj.id).values()) <= 1000
