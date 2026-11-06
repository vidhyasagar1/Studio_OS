"""Phase 4: approval risk/evidence/immutability, thresholds, reservations, category limits, centralized policy, audit."""
import sqlite3

import pytest

from studioos.core.exceptions import (ApprovalRequired, AuthenticationError, BudgetError, PermissionDenied,
                                      ValidationFailed)
from studioos.core.models import (ActionCategory as AC, ApprovalStatus, BudgetCategory as BC, ProviderStatus,
                                  RiskLevel, TaskStatus as S)
from studioos.governance.policy_manager import PolicyManager


@pytest.fixture
def fin(orch):
    p = orch.tasks.create_project("Money II")
    orch.budget.set_approved_budget(p.id, 1000, orch.people.owner)
    return orch, p


def spend_ap(o, pid, amount, cat=AC.PURCHASE, currency="USD", decide=True, who=None):
    ap = o.approvals.request(cat, "pack", "agent:asset_creator", project_id=pid, max_amount=amount, currency=currency)
    if decide:
        o.approvals.decide(ap.id, True, who or o.people.approver)
    return ap.id


def actual(o, pid, amount, ref, approval=None, cat=BC.ASSET, **kw):
    return o.budget.add_actual(pid, amount, "USD", cat, ref, approval, o.people.approver, **kw)


# ======================================================================= approvals
def test_every_approval_category_from_the_spec_exists_and_validates(orch):
    p = orch.tasks.create_project("A")
    assert {c.value for c in AC} >= {"purchase", "paid_subscription", "external_publish", "destructive_op",
                                     "production_release", "protected_git_operation", "budget_change",
                                     "external_api_activation", "external_data_transfer", "external_communication"}
    for cat in (AC.EXTERNAL_API_ACTIVATION, AC.EXTERNAL_DATA_TRANSFER, AC.EXTERNAL_COMMUNICATION):
        for kw in (dict(), dict(details="why"), dict(evidence=["doc"])):                   # reason AND evidence required
            with pytest.raises(ValidationFailed, match="reason.*evidence"):
                orch.approvals.request(cat, "s", "agent:x", **kw)
        ap = orch.approvals.request(cat, "s", "agent:x", details="why", evidence=["design doc", "ticket 12"])
        assert ap.evidence == ["design doc", "ticket 12"] and ap.status == ApprovalStatus.PENDING
    with pytest.raises(ValidationFailed, match="project_id"):                               # a budget change is scoped
        orch.approvals.request(AC.BUDGET_CHANGE, "s", "agent:x", details="d", evidence=["e"])
    bc = orch.approvals.request(AC.BUDGET_CHANGE, "s", "agent:x", details="d", evidence=["e"], project_id=p.id,
                                max_amount=500, currency="USD")
    assert bc.max_amount == 500 and bc.project_id == p.id


def test_risk_is_classified_stored_and_cannot_be_lowered(orch):
    expected = {AC.PURCHASE: "medium", AC.DESTRUCTIVE_OP: "high", AC.PROTECTED_GIT_OPERATION: "high",
                AC.EXTERNAL_PUBLISH: "critical", AC.PRODUCTION_RELEASE: "critical"}
    for cat, risk in expected.items():
        kw = dict(project_id=orch.tasks.create_project(f"r-{cat.value}").id, max_amount=5, currency="USD") \
            if cat == AC.PURCHASE else {}
        assert orch.approvals.request(cat, "s", "agent:x", **kw).risk.value == risk
    assert orch.approvals.request(AC.DESTRUCTIVE_OP, "s", "agent:x", risk=RiskLevel.CRITICAL).risk == RiskLevel.CRITICAL
    with pytest.raises(ValidationFailed, match="below 'critical'"):
        orch.approvals.request(AC.PRODUCTION_RELEASE, "s", "agent:x", risk=RiskLevel.LOW)
    for bad in (["x" * 501], [""], ["a"] * 21, [5]):
        with pytest.raises(ValidationFailed, match="evidence"):
            orch.approvals.request(AC.DESTRUCTIVE_OP, "s", "agent:x", evidence=bad)


def test_large_spend_needs_an_owner_but_small_spend_does_not(fin):
    o, p = fin
    big = o.approvals.request(AC.PURCHASE, "big", "agent:x", project_id=p.id, max_amount=5000, currency="USD")
    small = o.approvals.request(AC.PURCHASE, "small", "agent:x", project_id=p.id, max_amount=900, currency="USD")
    assert (big.required_permission, small.required_permission) == ("change_governance", "approve_requests")
    with pytest.raises(PermissionDenied, match="change_governance"):
        o.approvals.decide(big.id, True, o.people.approver)                                 # an approver is not enough
    assert o.approvals.get(big.id).status == ApprovalStatus.PENDING
    refused = o.audit.query(action_prefix="approval.decision_refused", result="denied")
    assert refused and refused[0].project_id == p.id and refused[0].actor == "Alice Approver"
    assert o.approvals.decide(big.id, True, o.people.owner).status == ApprovalStatus.APPROVED
    assert o.approvals.decide(small.id, True, o.people.approver).decided_by == "Alice Approver"
    rev = o.approvals.request(AC.BUDGET_CHANGE, "raise", "agent:x", project_id=p.id, max_amount=2500, currency="USD",
                              details="scope", evidence=["plan"])
    assert rev.required_permission == "change_governance"                                   # budget changes use the threshold too


def test_approval_records_are_immutable_and_decisions_final(orch):
    ap = orch.approvals.request(AC.DESTRUCTIVE_OP, "rm", "agent:x", details="why", evidence=["ticket"])
    c = orch.conn
    for col, val in (("subject", "other"), ("details", "x"), ("category", "purchase"), ("requested_by", "someone"),
                     ("risk", "low"), ("evidence", "[]"), ("expires_at", "2999-01-01"), ("required_permission", "x"),
                     ("project_id", 1), ("max_amount_minor", 1)):
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            c.execute(f"UPDATE approvals SET {col}=? WHERE id=?", (val, ap.id))
    decided = orch.approvals.decide(ap.id, False, orch.people.approver, "no")
    assert decided.decided_at and decided.decided_by == "Alice Approver"
    for sql, msg in (("UPDATE approvals SET status='approved' WHERE id=?", "final"),
                     ("UPDATE approvals SET decided_by='Mallory' WHERE id=?", "recorded decision"),
                     ("UPDATE approvals SET decision_note='edited' WHERE id=?", "recorded decision"),
                     ("DELETE FROM approvals WHERE id=?", "cannot be deleted")):
        with pytest.raises(sqlite3.DatabaseError, match=msg):
            c.execute(sql, (ap.id,))
    assert orch.approvals.get(ap.id).status == ApprovalStatus.REJECTED
    hist = [e.action for e in orch.approvals.history(ap.id)]                                # complete audit history
    assert {"approval.requested", "approval.rejected"} <= set(hist) and len(hist) == 2


# ======================================================================= budget II
def test_new_expense_categories_map_to_the_right_authorization(fin):
    o, p = fin
    cases = {BC.AI_SERVICES: AC.PAID_SUBSCRIPTION, BC.SOFTWARE_LICENSES: AC.PAID_SUBSCRIPTION,
             BC.CONTRACTORS: AC.PURCHASE, BC.ART_ANIMATION: AC.PURCHASE, BC.AUDIO: AC.PURCHASE,
             BC.HARDWARE: AC.PURCHASE, BC.MARKETING: AC.PURCHASE, BC.TESTING: AC.PURCHASE,
             BC.PUBLISHING: AC.PURCHASE, BC.INFRASTRUCTURE: AC.PURCHASE}
    assert len(BC) == 15
    for i, (cat, gate) in enumerate(cases.items()):
        wrong = AC.PURCHASE if gate == AC.PAID_SUBSCRIPTION else AC.PAID_SUBSCRIPTION
        with pytest.raises(ApprovalRequired, match=gate.value):
            actual(o, p.id, 10, f"w{i}", spend_ap(o, p.id, 10, wrong), cat=cat)
        e = actual(o, p.id, 10, f"r{i}", spend_ap(o, p.id, 10, gate), cat=cat)
        assert e.category == cat and e.amount == 10
    assert o.budget.summary(p.id).actual == 100.0


def test_proposed_cost_commitment_reservation_and_actual_are_separate(fin):
    o, p = fin
    o.budget.add_planned(p.id, 700, BC.MARKETING, "campaign idea")
    s = o.budget.summary(p.id)
    assert (s.planned, s.reserved, s.actual, s.available) == (700, 0, 0, 1000)               # a proposal commits nothing
    r = o.budget.reserve(p.id, 300, "USD", BC.MARKETING, "PO-1", spend_ap(o, p.id, 300), o.people.approver)
    s = o.budget.summary(p.id)
    assert (s.reserved, s.actual, s.available, s.remaining) == (300, 0, 700, 1000)           # holds funds, spends none
    e = actual(o, p.id, 250, "INV-1", cat=BC.MARKETING, reservation_id=r.id)
    s = o.budget.summary(p.id)
    assert (s.reserved, s.actual, s.available, s.remaining) == (0, 250, 750, 750)
    assert e.reservation_id == r.id and e.approval_id == r.approval_id
    assert o.budget.reservation(r.id).status == "consumed"


def test_reservations_hold_funds_and_enforce_the_same_rules(fin):
    o, p = fin
    r = o.budget.reserve(p.id, 800, "USD", BC.CONTRACTORS, "PO-A", spend_ap(o, p.id, 800), o.people.approver)
    with pytest.raises(BudgetError, match="would exceed the approved budget"):               # the rest is held
        actual(o, p.id, 300, "x", spend_ap(o, p.id, 300))
    with pytest.raises(BudgetError, match="duplicate reservation"):
        o.budget.reserve(p.id, 10, "USD", BC.CONTRACTORS, "PO-A", spend_ap(o, p.id, 10), o.people.approver)
    for who in ("Vidhya", o.agent_principal("asset_creator"), o.people.operator, o.people.viewer):
        with pytest.raises(PermissionDenied):
            o.budget.reserve(p.id, 10, "USD", BC.AUDIO, "PO-B", spend_ap(o, p.id, 10), who)
    with pytest.raises(ApprovalRequired):
        o.budget.reserve(p.id, 10, "USD", BC.AUDIO, "PO-C", None, o.people.approver)
    with pytest.raises(BudgetError, match="project budget is in USD, not EUR"):
        o.budget.reserve(p.id, 10, "EUR", BC.AUDIO, "PO-D", spend_ap(o, p.id, 10, currency="EUR"), o.people.approver)
    with pytest.raises(BudgetError, match="below actual spend plus reservations"):
        o.budget.set_approved_budget(p.id, 500, o.people.approver)
    rel = o.budget.release_reservation(r.id, o.people.approver, "vendor cancelled")
    assert rel.status == "released" and o.budget.summary(p.id).available == 1000
    with pytest.raises(BudgetError, match="already released"):
        o.budget.release_reservation(r.id, o.people.approver, "again")
    with pytest.raises(BudgetError, match="not active"):
        actual(o, p.id, 10, "late", cat=BC.CONTRACTORS, reservation_id=r.id)
    assert len(o.budget.reservations(p.id)) == 1 and o.budget.reservations(p.id, "active") == []


def test_actual_against_a_reservation_is_strictly_matched(fin):
    o, p = fin
    r = o.budget.reserve(p.id, 100, "USD", BC.HARDWARE, "PO-H", spend_ap(o, p.id, 100), o.people.approver)
    with pytest.raises(BudgetError, match="category/currency"):
        actual(o, p.id, 50, "a", cat=BC.AUDIO, reservation_id=r.id)
    with pytest.raises(BudgetError, match="exceeds the reservation"):
        actual(o, p.id, 100.01, "b", cat=BC.HARDWARE, reservation_id=r.id)
    other = o.tasks.create_project("Other")
    o.budget.set_approved_budget(other.id, 500, o.people.owner)
    with pytest.raises(BudgetError, match="does not belong"):
        o.budget.add_actual(other.id, 10, "USD", BC.HARDWARE, "c", None, o.people.approver, reservation_id=r.id)
    actual(o, p.id, 100, "ok", cat=BC.HARDWARE, reservation_id=r.id)
    with pytest.raises(BudgetError, match="not active"):                                   # one use only
        actual(o, p.id, 1, "twice", cat=BC.HARDWARE, reservation_id=r.id)
    r2 = o.budget.reserve(p.id, 50, "USD", BC.HARDWARE, "PO-H2", spend_ap(o, p.id, 50), o.people.approver)
    o.approvals.revoke(r2.approval_id, o.people.owner, "withdrawn")
    with pytest.raises(ApprovalRequired, match="revoked"):
        actual(o, p.id, 10, "after-revoke", cat=BC.HARDWARE, reservation_id=r2.id)
    assert o.budget.reservation(r2.id).status == "active"                                  # a refusal changes nothing


def test_reservation_records_cannot_be_tampered_with(fin):
    o, p = fin
    r = o.budget.reserve(p.id, 100, "USD", BC.TESTING, "PO-T", spend_ap(o, p.id, 100), o.people.approver)
    c = o.conn
    for col, val in (("amount_minor", 1), ("category", "audio"), ("reference", "x"), ("approval_id", 1), ("project_id", 99)):
        with pytest.raises(sqlite3.DatabaseError, match="cannot be altered"):
            c.execute(f"UPDATE budget_reservations SET {col}=? WHERE id=?", (val, r.id))
    with pytest.raises(sqlite3.DatabaseError, match="cannot be deleted"):
        c.execute("DELETE FROM budget_reservations")
    o.budget.release_reservation(r.id, o.people.approver, "done")
    with pytest.raises(sqlite3.DatabaseError, match="cannot be reopened"):
        c.execute("UPDATE budget_reservations SET status='active' WHERE id=?", (r.id,))


def test_category_limits_cap_spending_and_reservations(fin):
    o, p = fin
    for who in ("Vidhya", o.agent_principal("asset_creator"), o.people.operator, o.people.viewer):
        with pytest.raises(PermissionDenied):
            o.budget.set_category_limit(p.id, BC.MARKETING, 100, who)
    o.budget.set_category_limit(p.id, BC.MARKETING, 300, o.people.approver, "launch budget")
    o.budget.set_category_limit(p.id, BC.AUDIO, 600, o.people.approver)
    with pytest.raises(BudgetError, match="add up to more than the approved budget"):
        o.budget.set_category_limit(p.id, BC.ART_ANIMATION, 200, o.people.approver)
    assert o.budget.category_limits(p.id) == {"marketing": 300.0, "audio": 600.0}
    assert o.budget.summary(p.id).allocated == 900.0
    actual(o, p.id, 200, "m1", spend_ap(o, p.id, 200), cat=BC.MARKETING)
    with pytest.raises(BudgetError, match="marketing category limit"):
        actual(o, p.id, 150, "m2", spend_ap(o, p.id, 150), cat=BC.MARKETING)
    with pytest.raises(BudgetError, match="marketing category limit"):
        o.budget.reserve(p.id, 150, "USD", BC.MARKETING, "PO-M", spend_ap(o, p.id, 150), o.people.approver)
    actual(o, p.id, 100, "m3", spend_ap(o, p.id, 100), cat=BC.MARKETING)                      # exactly the remainder
    actual(o, p.id, 300, "x1", spend_ap(o, p.id, 300), cat=BC.INFRASTRUCTURE)                  # uncapped category is fine
    with pytest.raises(BudgetError, match="below what the category already uses"):
        o.budget.set_category_limit(p.id, BC.MARKETING, 250, o.people.approver)
    assert o.budget.set_category_limit(p.id, BC.MARKETING, 350, o.people.approver)["amount"] == 350.0
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        o.conn.execute("UPDATE budget_category_limits SET amount_minor=1")
    with pytest.raises(BudgetError, match="approved budget before setting"):
        o.budget.set_category_limit(o.tasks.create_project("none").id, BC.AUDIO, 1, o.people.approver)


def test_budget_report_reflects_recorded_facts(fin):
    o, p = fin
    o.budget.set_category_limit(p.id, BC.MARKETING, 400, o.people.approver)
    o.budget.add_planned(p.id, 50, BC.MARKETING)
    r = o.budget.reserve(p.id, 100, "USD", BC.MARKETING, "PO-R", spend_ap(o, p.id, 100), o.people.approver)
    actual(o, p.id, 60, "i1", spend_ap(o, p.id, 60), cat=BC.AUDIO)
    with pytest.raises(BudgetError):
        actual(o, p.id, 10_000, "huge", spend_ap(o, p.id, 10_000, who=o.people.owner))
    rep = o.budget.report(p.id)
    assert (rep["approved"], rep["reserved"], rep["actual"], rep["available"], rep["remaining"]) == (1000.0, 100.0, 60.0, 840.0, 940.0)
    assert rep["categories"]["marketing"] == {"limit": 400.0, "planned": 50.0, "reserved": 100.0, "actual": 0.0}
    assert rep["categories"]["audio"]["actual"] == 60.0 and rep["revisions"] == 1
    assert rep["rejected_attempts"] == 1 and rep["ledger_entries"] == 1 and rep["allocated_to_categories"] == 400.0
    assert r.id


def test_spending_on_an_inactive_project_is_denied_by_policy_and_recorded(fin):
    o, p = fin
    ap = spend_ap(o, p.id, 50)
    o.tasks.set_project_status(p.id, "on_hold", o.people.operator)
    with pytest.raises(PermissionDenied, match="on_hold"):
        actual(o, p.id, 10, "held", ap)
    assert not o.approvals.get(ap).consumed and o.budget.rejections(p.id)[0]["reference"] == "held"
    assert o.audit.query(action_prefix="policy.spending.record", result="denied", project_id=p.id)
    o.tasks.set_project_status(p.id, "active", o.people.operator)
    assert actual(o, p.id, 10, "active-again", ap).amount == 10


# ======================================================================= policy engine
def test_policy_is_default_deny_and_audits_denials(orch):
    d = orch.policy.evaluate("nonexistent", "anything")
    assert (d.allowed, d.rule) == (False, "default_deny") and "denied by default" in d.reason
    assert not orch.policy.evaluate("agent", "unknown_action").allowed
    with pytest.raises(PermissionDenied, match="default"):
        orch.policy.enforce("nonexistent", "anything", principal="x", resource="r")
    e = orch.audit.query(action_prefix="policy.nonexistent", result="denied")[0]
    assert e.category == "security" and e.details["rule"] == "default_deny"


def test_policy_decides_who_may_trigger_execution(orch):
    p = orch.people
    t = orch.tasks.create_task(orch.tasks.create_project("X").id, "t", acceptance_criteria=["c"],
                               assignee_agent_id="qa_engineer")
    ok = lambda who, **kw: orch.policy.evaluate("agent", "execute_task", principal=who, project_id=t.project_id,
                                                attrs={"agent_id": "qa_engineer", **kw})
    assert ok(p.operator).allowed and ok(orch.identity.issue_system("scheduler")).allowed
    for who in (orch.agent_principal("qa_engineer"), p.viewer, "Vidhya", None):
        assert not ok(who).allowed
    assert "agents cannot trigger" in ok(orch.agent_principal("qa_engineer")).reason
    orch.agents.pause("qa_engineer", "x")
    assert "paused" in ok(p.operator).reason
    orch.agents.activate("qa_engineer", p.operator)
    orch.tasks.set_project_status(t.project_id, "archived", p.operator)
    assert "archived" in ok(p.operator).reason


def test_policy_rules_for_providers_publishing_external_actions_and_git(orch):
    pol = orch.policy
    use = lambda status, **a: pol.evaluate("provider", "use", resource="x", attrs={"status": status, **a})
    assert use(ProviderStatus.AVAILABLE).allowed
    for st in (ProviderStatus.DISABLED, ProviderStatus.NOT_CONFIGURED, ProviderStatus.ERROR):
        assert not use(st).allowed
    ext = use(ProviderStatus.AVAILABLE, external=True)
    assert not ext.allowed and ext.requires_approval == AC.EXTERNAL_API_ACTIVATION
    with pytest.raises(ApprovalRequired, match="external_api_activation"):                    # reported as a missing approval
        pol.enforce("provider", "use", resource="x", attrs={"status": ProviderStatus.AVAILABLE, "external": True})
    pub = pol.evaluate("publishing", "publish", principal=orch.people.owner)
    assert not pub.allowed and pub.requires_approval == AC.EXTERNAL_PUBLISH and "not implemented" in pub.reason
    for action, cat in (("activate_api", AC.EXTERNAL_API_ACTIVATION), ("transfer_data", AC.EXTERNAL_DATA_TRANSFER),
                        ("communicate", AC.EXTERNAL_COMMUNICATION)):
        d = pol.evaluate("external", action, principal=orch.people.owner, attrs={"approval_id": 1})
        assert not d.allowed and d.requires_approval == cat                                  # even with an approval attached
    assert pol.evaluate("git", "operate", principal=orch.people.operator, attrs={"args": ["log"], "branch": "main"}).allowed
    g = pol.evaluate("git", "operate", principal=orch.people.operator, attrs={"args": ["push", "origin", "main"], "branch": "develop"})
    assert not g.allowed and g.requires_approval == AC.PROTECTED_GIT_OPERATION


def test_policy_rules_for_data_filesystem_spending_and_unity(orch, sandbox):
    pol, p = orch.policy, orch.people
    read = lambda scope, **a: pol.evaluate("data", "read_memory", project_id=1, attrs={"scope": scope, **a}).allowed
    assert read("studio") and read("project", memory_project_id=1) and not read("project", memory_project_id=2)
    assert read("agent", memory_agent_id="qa_engineer", agent_id="qa_engineer")
    assert not read("agent", memory_agent_id="qa_engineer", agent_id="game_designer") and not read("weird")
    (sandbox.imports / "a.md").write_text("x")
    (sandbox.outside / "b.md").write_text("x")
    fs = lambda path: pol.evaluate("filesystem", "read", principal=orch.people.operator, resource=str(path), attrs={"kind": "import", "suffixes": {".md"}})
    assert fs(sandbox.imports / "a.md").allowed
    denied = fs(sandbox.outside / "b.md")
    assert not denied.allowed and "outside the allowed folders" in denied.reason
    pid = orch.tasks.create_project("S").id
    sp = lambda who: pol.evaluate("spending", "record", principal=who, project_id=pid).allowed
    assert sp(p.approver) and sp(p.owner)
    assert not any(sp(w) for w in (p.operator, p.viewer, "Vidhya", orch.agent_principal("asset_creator"), None))
    ub = lambda who: pol.evaluate("unity", "record_build", principal=who).allowed
    assert ub(p.operator) and not ub(orch.agent_principal("release_manager")) and not ub("Vidhya")


def test_policy_checks_are_actually_invoked_by_the_services(orch, monkeypatch):
    seen = []
    real = PolicyManager.enforce

    def spy(self, domain, action, **kw):
        seen.append((domain, action))
        return real(self, domain, action, **kw)

    monkeypatch.setattr(PolicyManager, "enforce", spy)
    p = orch.tasks.create_project("Spy")
    orch.budget.set_approved_budget(p.id, 500, orch.people.approver)
    orch.budget.reserve(p.id, 50, "USD", BC.AUDIO, "r1", spend_ap(orch, p.id, 50), orch.people.approver)
    actual(orch, p.id, 20, "a1", spend_ap(orch, p.id, 20))
    ch = orch.approvals.request(AC.BUDGET_CHANGE, "up", "agent:x", project_id=p.id, max_amount=600, currency="USD",
                                details="d", evidence=["e"])
    orch.approvals.decide(ch.id, True, orch.people.approver)
    orch.budget.set_approved_budget(p.id, 600, orch.people.approver, approval_id=ch.id)
    t = orch.tasks.create_task(p.id, "t", acceptance_criteria=["c"], assignee_agent_id="qa_engineer")
    orch.tasks.submit(t.id)
    orch.tasks.refresh(p.id)
    orch.runtime.execute(t.id, "deterministic", orch.people.operator)
    assert {("spending", "reserve"), ("spending", "record"), ("budget", "change"), ("agent", "execute_task")} <= set(seen)


# ======================================================================= audit
def test_audit_records_project_result_actor_and_resource(orch):
    p = orch.tasks.create_project("Aud")
    t = orch.tasks.create_task(p.id, "T", acceptance_criteria=["c"], assignee_agent_id="game_designer", actor=orch.people.operator)
    e = orch.audit.query(action_prefix="task.created", project_id=p.id)[0]
    assert (e.entity_type, e.entity_id, e.project_id, e.result, e.actor, e.actor_verified) == (
        "task", str(t.id), p.id, "success", "Oscar Operator", True) and e.at and e.details["title"] == "T"
    with pytest.raises(AuthenticationError):
        orch.approvals.decide(1, True, "Claude")
    with pytest.raises(PermissionDenied):
        orch.budget.set_approved_budget(p.id, 5, orch.people.operator)
    with pytest.raises(AuthenticationError):
        orch.identity.authenticate("Vidhya", "wrong wrong wrong")
    denied = {x.action for x in orch.audit.query(result="denied", limit=100)}
    assert {"auth.denied", "auth.failed"} <= denied
    assert orch.audit.query(result="success", action_prefix="auth.succeeded")
    for x in orch.audit.query(project_id=p.id):
        assert x.project_id == p.id
    assert orch.audit.query(project_id=987654) == []
    with pytest.raises(ValueError):
        orch.audit.log("x", "a", result="maybe")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        orch.conn.execute("UPDATE audit_log SET result='success'")
