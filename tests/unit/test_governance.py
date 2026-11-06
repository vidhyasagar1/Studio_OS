import sqlite3
from datetime import timedelta

import pytest

from studioos.core.database import utcnow
from studioos.core.exceptions import (ApprovalRequired, NotFoundError, PermissionDenied,
                                      ValidationFailed)
from studioos.core.models import ActionCategory as AC, ApprovalStatus, TaskStatus as S
from studioos.governance.approval_manager import ApprovalManager


class Clock:
    def __init__(self):
        self.now = utcnow()

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += timedelta(**kw)


def approve(o, cat=AC.DESTRUCTIVE_OP, **kw):
    ap = o.approvals.request(cat, "x", "agent:requester", **kw)
    o.approvals.decide(ap.id, True, o.people.owner)
    return ap.id


def test_only_verified_authorized_humans_decide(orch):
    ap = orch.approvals.request(AC.DESTRUCTIVE_OP, "rm", "agent:x")
    p = orch.people
    attempts = [orch.agent_principal("qa_engineer"), orch.identity.issue_system("workflow"),
                p.operator, p.viewer,                      # real humans WITHOUT approval authority
                "Vidhya", "agent:qa", "AI", "system", "Claude", "Agent Smith", "agent_007", "automation", ""]
    for who in attempts:
        with pytest.raises(PermissionDenied):
            orch.approvals.decide(ap.id, True, who)
    assert orch.approvals.get(ap.id).status == ApprovalStatus.PENDING
    assert orch.audit.query(action_prefix="approval.decision_refused")       # refusals are audited
    assert orch.approvals.decide(ap.id, True, p.approver).decided_by == "Alice Approver"


def test_request_validation(orch):
    pid = orch.tasks.create_project("P").id
    bad = [dict(category="nonsense", subject="s"), dict(category=AC.DESTRUCTIVE_OP, subject=" "),
           dict(category=AC.DESTRUCTIVE_OP, subject="s", ttl_hours=0),
           dict(category=AC.DESTRUCTIVE_OP, subject="s", ttl_hours=10_000),
           dict(category=AC.PURCHASE, subject="s"),                                          # spend needs scope
           dict(category=AC.PURCHASE, subject="s", project_id=pid, max_amount=-5, currency="USD"),
           dict(category=AC.PURCHASE, subject="s", project_id=pid, max_amount=5, currency="XXX"),
           dict(category=AC.PURCHASE, subject="s", project_id=999, max_amount=5, currency="USD"),
           dict(category=AC.DESTRUCTIVE_OP, subject="s", max_amount=5, currency="USD")]      # amount on non-spend
    for kwargs in bad:
        with pytest.raises((ValidationFailed, NotFoundError)):
            orch.approvals.request(requested_by="agent:x", **kwargs)
    with pytest.raises(ValidationFailed):
        orch.approvals.request(AC.DESTRUCTIVE_OP, "s", " ")


def test_approval_lifecycle_pending_queue_and_single_use(orch):
    a, owner = orch.approvals, orch.people.owner
    ap = a.request(AC.DESTRUCTIVE_OP, "rm", "agent:x", details="why")
    assert [p.id for p in a.pending()] == [ap.id]
    with pytest.raises(ApprovalRequired, match="pending"):
        a.consume(ap.id, AC.DESTRUCTIVE_OP)
    a.decide(ap.id, True, owner, "ok")
    assert a.pending() == []
    with pytest.raises(ApprovalRequired, match="not 'external_publish'"):
        a.consume(ap.id, AC.EXTERNAL_PUBLISH)
    a.consume(ap.id, AC.DESTRUCTIVE_OP)
    with pytest.raises(ApprovalRequired, match="already used"):
        a.consume(ap.id, AC.DESTRUCTIVE_OP)
    with pytest.raises(ValidationFailed, match="already"):
        a.decide(ap.id, False, owner)
    rej = a.request(AC.DESTRUCTIVE_OP, "rm2", "agent:x")
    a.decide(rej.id, False, owner)
    assert a.get(rej.id).status == ApprovalStatus.REJECTED
    with pytest.raises(ApprovalRequired, match="rejected"):
        a.consume(rej.id, AC.DESTRUCTIVE_OP)
    for bad in (None, 9999):
        with pytest.raises(ApprovalRequired):
            a.consume(bad, AC.DESTRUCTIVE_OP)
    actions = [e.action for e in a.history(ap.id)]
    assert {"approval.requested", "approval.approved", "approval.consumed"} <= set(actions)


def test_decisions_are_audited_with_verified_principal(orch):
    ap = orch.approvals.request(AC.DESTRUCTIVE_OP, "rm", "agent:x")
    orch.approvals.decide(ap.id, True, orch.people.approver)
    e = orch.audit.query(action_prefix="approval.approved")[0]
    assert (e.actor, e.actor_type, e.actor_verified) == ("Alice Approver", "user", True)
    assert orch.audit.query(action_prefix="approval.requested")[0].actor_verified is False   # plain-string actor


def test_expiration(orch):
    clock = Clock()
    a = ApprovalManager(orch.conn, orch.audit, clock=clock, identity=orch.identity)
    pending = a.request(AC.DESTRUCTIVE_OP, "p", "agent:x", ttl_hours=1)
    approved = a.request(AC.DESTRUCTIVE_OP, "a", "agent:x", ttl_hours=2)
    a.decide(approved.id, True, orch.people.owner)
    clock.advance(hours=3)
    assert a.pending() == []
    assert a.get(pending.id).status == ApprovalStatus.EXPIRED
    with pytest.raises(ValidationFailed):
        a.decide(pending.id, True, orch.people.owner)
    with pytest.raises(ApprovalRequired, match="expired"):
        a.consume(approved.id, AC.DESTRUCTIVE_OP)


def test_revocation(orch):
    a, p = orch.approvals, orch.people
    ap = a.request(AC.DESTRUCTIVE_OP, "rm", "agent:x")
    with pytest.raises(ValidationFailed):                    # only approved approvals can be revoked
        a.revoke(ap.id, p.owner, "no")
    a.decide(ap.id, True, p.owner)
    for who in (p.operator, "Vidhya", orch.agent_principal("qa_engineer")):
        with pytest.raises(PermissionDenied):
            a.revoke(ap.id, who, "nope")
    with pytest.raises(ValidationFailed):
        a.revoke(ap.id, p.owner, " ")
    assert a.revoke(ap.id, p.owner, "changed our mind").revoked
    assert a.get(ap.id).revoked_by == "Vidhya"
    with pytest.raises(ApprovalRequired, match="revoked"):
        a.consume(ap.id, AC.DESTRUCTIVE_OP)
    with pytest.raises(ValidationFailed, match="already revoked"):
        a.revoke(ap.id, p.owner, "again")
    assert not a.is_valid_gate(ap.id, AC.DESTRUCTIVE_OP) and not a.is_valid_gate(None, AC.DESTRUCTIVE_OP)


def test_database_refuses_forged_approvals(orch):
    """Defence in depth: even raw SQL cannot grant an approval without an authorized operator."""
    ap = orch.approvals.request(AC.DESTRUCTIVE_OP, "rm", "agent:x")
    for decider in ("agent:x", "Claude", None, "Oscar Operator", "Vera Viewer"):
        with pytest.raises(sqlite3.DatabaseError, match="authorized operator"):
            orch.conn.execute("UPDATE approvals SET status='approved', decided_by=? WHERE id=?", (decider, ap.id))
    with pytest.raises(sqlite3.DatabaseError, match="created pending"):
        orch.conn.execute("INSERT INTO approvals (category,subject,status,requested_by,created_at,expires_at) "
                          "VALUES ('purchase','x','approved','a','t','t')")
    orch.identity.deactivate_operator("Alice Approver", orch.people.owner)
    with pytest.raises(sqlite3.DatabaseError, match="authorized operator"):
        orch.conn.execute("UPDATE approvals SET status='approved', decided_by='Alice Approver' WHERE id=?", (ap.id,))


def test_audit_completeness_and_immutability(orch):
    p = orch.tasks.create_project("P")
    t = orch.tasks.create_task(p.id, "T", acceptance_criteria=["c"])
    orch.tasks.submit(t.id, actor="agent:ceo_studio_director")
    orch.budget.add_planned(p.id, 10, description="x")
    cats = {e.category for e in orch.audit.recent(100)}
    assert {"task", "agent", "project", "budget", "security"} <= cats
    assert {"user", "agent", "system"} <= {e.actor_type for e in orch.audit.recent(200)}
    assert orch.audit.query(entity_type="task", entity_id=str(t.id), action_prefix="task.status")
    e = orch.audit.log("human", "config.changed", "settings", "log_level", category="config",
                       details={"api_key": "token=abc123", "mail": "a@b.com"})
    assert "abc123" not in str(e.details) and "a@b.com" not in str(e.details)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        orch.conn.execute("DELETE FROM audit_log")


def test_gated_task_needs_matching_approval(orch):
    tm = orch.tasks
    p = tm.create_project("P")
    t = tm.create_task(p.id, "Publish", acceptance_criteria=["c"], approval_category=AC.EXTERNAL_PUBLISH,
                       assignee_agent_id="marketing_agent")
    tm.submit(t.id)
    tm.refresh(p.id)
    assert tm.get_task(t.id).status == S.ASSIGNED
    with pytest.raises(ApprovalRequired):
        tm.transition(t.id, S.IN_PROGRESS, "human")
    wrong = approve(orch, AC.DESTRUCTIVE_OP)
    with pytest.raises(ApprovalRequired):
        tm.transition(t.id, S.IN_PROGRESS, "human", approval_id=wrong)
    good = approve(orch, AC.EXTERNAL_PUBLISH)
    started = tm.transition(t.id, S.IN_PROGRESS, "human", approval_id=good)
    assert started.status == S.IN_PROGRESS and started.gate_approval_id == good
    assert orch.approvals.get(good).consumed


def test_failed_consume_rolls_back_transition(orch):
    tm = orch.tasks
    p = tm.create_project("P")
    t = tm.create_task(p.id, "Pub", acceptance_criteria=["c"], approval_category=AC.PRODUCTION_RELEASE,
                       assignee_agent_id="release_manager")
    tm.submit(t.id)
    tm.refresh(p.id)
    with pytest.raises(ApprovalRequired):
        tm.transition(t.id, S.IN_PROGRESS, "human")
    assert tm.get_task(t.id).status == S.ASSIGNED


def test_destructive_task_deletion(orch):
    tm = orch.tasks
    t = tm.create_task(tm.create_project("P").id, "Oops")
    with pytest.raises(ApprovalRequired):
        tm.delete_task(t.id)
    tm.delete_task(t.id, approval_id=approve(orch, AC.DESTRUCTIVE_OP))
    with pytest.raises(NotFoundError):
        tm.get_task(t.id)
    assert orch.audit.query(action_prefix="task.deleted")


def test_git_policy_classification(orch):
    p = orch.policy
    assert p.required_for_git(["status"], "main") == set()
    assert p.required_for_git(["commit", "-m", "x"], "develop") == set()
    assert p.required_for_git(["commit"], "main") == {AC.PROTECTED_GIT_OPERATION}
    assert p.required_for_git(["push", "origin", "main"], "develop") == {AC.PROTECTED_GIT_OPERATION}
    assert p.required_for_git(["push", "origin", "HEAD:main"], "develop") == {AC.PROTECTED_GIT_OPERATION}
    assert p.required_for_git(["push", "--force", "origin", "main"], "develop") == {
        AC.PROTECTED_GIT_OPERATION, AC.DESTRUCTIVE_OP}
    assert p.required_for_git(["reset", "--hard"], "develop") == {AC.DESTRUCTIVE_OP}
    assert p.required_for_git(["branch", "-D", "x"], "develop") == {AC.DESTRUCTIVE_OP}
    assert p.required_for_git(["weird-new-command"], "develop") == {AC.DESTRUCTIVE_OP}
    assert p.required_for_git(["merge", "feature"], "release/1.0") == {AC.PROTECTED_GIT_OPERATION}
    assert not p.is_protected_branch("develop") and p.is_protected_branch("MAIN")


def test_git_policy_enforcement(orch):
    with pytest.raises(ApprovalRequired):
        orch.policy.check_git(["push", "origin", "main"], "develop")
    ap = approve(orch, AC.PROTECTED_GIT_OPERATION)
    orch.policy.check_git(["push", "origin", "main"], "develop", {AC.PROTECTED_GIT_OPERATION: ap})
    with pytest.raises(ApprovalRequired):                               # consumed
        orch.policy.check_git(["push", "origin", "main"], "develop", {AC.PROTECTED_GIT_OPERATION: ap})
    orch.policy.check_git(["log"], "main")
    with pytest.raises(ApprovalRequired):
        orch.policy.gate(AC.PRODUCTION_RELEASE, None)
