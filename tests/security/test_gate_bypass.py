"""Critical issue B: approval gates cannot be removed, changed, or skipped."""
import sqlite3

import pytest

from studioos.core.exceptions import ApprovalRequired, PermissionDenied, ValidationFailed
from studioos.core.models import ActionCategory as AC, TaskStatus as S


@pytest.fixture
def gated(orch):
    """A submitted, assigned task gated on EXTERNAL_PUBLISH."""
    proj = orch.tasks.create_project("Gate")
    t = orch.tasks.create_task(proj.id, "Publish devlog", acceptance_criteria=["c"],
                               approval_category=AC.EXTERNAL_PUBLISH, assignee_agent_id="marketing_agent")
    orch.tasks.submit(t.id)
    orch.tasks.refresh(proj.id)
    assert orch.tasks.get_task(t.id).status == S.ASSIGNED
    return orch, t


def grant(o, cat=AC.EXTERNAL_PUBLISH):
    ap = o.approvals.request(cat, "x", "agent:marketing_agent")
    o.approvals.decide(ap.id, True, o.people.owner)
    return ap.id


def test_original_bypass_update_task_cannot_remove_the_gate(gated):
    """Phase 1 audit: update_task(approval_category=None) then start without approval."""
    o, t = gated
    for fields in ({"approval_category": None}, {"approval_category": AC.PURCHASE},
                   {"approval_category": "paid_subscription"}, {"gate_approval_id": 1}):
        with pytest.raises(ValidationFailed, match="protected"):
            o.tasks.update_task(t.id, "agent:marketing_agent", **fields)
    assert o.tasks.get_task(t.id).approval_category == AC.EXTERNAL_PUBLISH
    with pytest.raises(ApprovalRequired):
        o.tasks.transition(t.id, S.IN_PROGRESS, "agent:marketing_agent")


def test_gate_changes_need_owner_authority_and_are_audited(gated):
    o, t = gated
    p = o.people
    for who in ("Vidhya", "agent:marketing_agent", o.agent_principal("marketing_agent"), p.operator,
                p.approver, p.viewer):
        with pytest.raises(PermissionDenied):
            o.tasks.set_approval_requirement(t.id, None, who, "please")
    with pytest.raises(ValidationFailed, match="reason"):
        o.tasks.set_approval_requirement(t.id, None, p.owner, "  ")
    changed = o.tasks.set_approval_requirement(t.id, AC.PRODUCTION_RELEASE, p.owner, "bigger blast radius")
    assert changed.approval_category == AC.PRODUCTION_RELEASE
    removed = o.tasks.set_approval_requirement(t.id, None, p.owner, "internal-only now")
    assert removed.approval_category is None
    e = o.audit.query(action_prefix="task.approval_requirement_changed")
    assert [(x.details["from_category"], x.details["to_category"], x.details["weakened"]) for x in reversed(e)] == [
        ("external_publish", "production_release", False), ("production_release", None, True)]
    assert all(x.actor == "Vidhya" and x.actor_verified and x.details["reason"] for x in e)
    assert o.tasks.set_approval_requirement(t.id, None, p.owner, "no-op").approval_category is None


def test_gate_can_only_change_before_work_starts(gated):
    o, t = gated
    o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=grant(o))
    with pytest.raises(ValidationFailed, match="before work starts"):
        o.tasks.set_approval_requirement(t.id, None, o.people.owner, "too late")
    assert o.tasks.get_task(t.id).approval_category == AC.EXTERNAL_PUBLISH


def test_changing_the_gate_resets_any_prior_approval_link(gated):
    o, t = gated
    o.tasks.set_approval_requirement(t.id, AC.PRODUCTION_RELEASE, o.people.owner, "tighten")
    with pytest.raises(ApprovalRequired, match="production_release"):
        o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=grant(o, AC.EXTERNAL_PUBLISH))
    assert o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=grant(o, AC.PRODUCTION_RELEASE)
                              ).status == S.IN_PROGRESS


def test_starting_without_wrong_pending_rejected_expired_or_reused_approval_fails(gated):
    o, t = gated
    with pytest.raises(ApprovalRequired):
        o.tasks.transition(t.id, S.IN_PROGRESS, "human")                                   # none
    with pytest.raises(ApprovalRequired, match="does not exist"):
        o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=424242)
    with pytest.raises(ApprovalRequired, match="not 'external_publish'"):
        o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=grant(o, AC.DESTRUCTIVE_OP))
    pend = o.approvals.request(AC.EXTERNAL_PUBLISH, "x", "agent:x")
    with pytest.raises(ApprovalRequired, match="pending"):
        o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=pend.id)
    o.approvals.decide(pend.id, False, o.people.owner)
    with pytest.raises(ApprovalRequired, match="rejected"):
        o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=pend.id)
    assert o.tasks.get_task(t.id).status == S.ASSIGNED
    used = grant(o)
    o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=used)
    t2 = o.tasks.create_task(o.tasks.get_task(t.id).project_id, "Second", acceptance_criteria=["c"],
                             approval_category=AC.EXTERNAL_PUBLISH, assignee_agent_id="marketing_agent")
    o.tasks.submit(t2.id)
    o.tasks.refresh(t2.project_id)
    with pytest.raises(ApprovalRequired, match="already used"):                            # single use
        o.tasks.transition(t2.id, S.IN_PROGRESS, "human", approval_id=used)


def test_revoked_approval_cannot_start_a_task(gated):
    o, t = gated
    ap = grant(o)
    o.approvals.revoke(ap, o.people.owner, "no longer authorized")
    with pytest.raises(ApprovalRequired, match="revoked"):
        o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=ap)
    assert o.tasks.get_task(t.id).status == S.ASSIGNED


def test_revocation_after_start_stops_execution_at_the_boundary(gated):
    o, t = gated
    ap = grant(o)
    o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=ap)
    rec = o.executions.schedule(t.id, "deterministic", "Vidhya")
    o.approvals.revoke(ap, o.people.owner, "stop")
    with pytest.raises(ApprovalRequired, match="revoked"):
        o.executions.run(rec.id, "Vidhya")
    assert o.executions.get(rec.id).status.value == "scheduled"              # nothing ran


def test_execution_boundary_checks_the_gate_not_just_task_creation(gated):
    o, t = gated
    rec = o.executions.schedule(t.id, "deterministic", "Vidhya")             # scheduling is only planning
    with pytest.raises(ApprovalRequired, match="must be started with an approval"):
        o.executions.run(rec.id, "Vidhya")
    o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=grant(o))
    assert o.executions.run(rec.id, "Vidhya").status.value == "executed"
    # un-gated tasks are unaffected
    plain = o.tasks.create_task(o.tasks.get_task(t.id).project_id, "Plain", acceptance_criteria=["c"],
                                assignee_agent_id="game_designer")
    o.tasks.submit(plain.id)
    o.tasks.refresh(plain.project_id)
    assert o.executions.run(o.executions.schedule(plain.id, "deterministic", "Vidhya").id, "Vidhya")


def test_alternative_update_paths_are_blocked_by_the_database(gated):
    """Defence in depth: other code paths (or raw SQL) cannot alter or skip the gate either."""
    o, t = gated
    c = o.conn
    for value in (None, "purchase"):
        with pytest.raises(sqlite3.DatabaseError, match="protected"):
            c.execute("UPDATE tasks SET approval_category=? WHERE id=?", (value, t.id))
    with pytest.raises(sqlite3.DatabaseError, match="cannot start without a satisfied approval"):
        c.execute("UPDATE tasks SET status='in_progress' WHERE id=?", (t.id,))
    ap_unused = grant(o)                                                       # approved but NOT consumed
    with pytest.raises(sqlite3.DatabaseError, match="valid, consumed approval"):
        c.execute("UPDATE tasks SET status='in_progress', gate_approval_id=? WHERE id=?", (ap_unused, t.id))
    wrong_cat = grant(o, AC.DESTRUCTIVE_OP)
    o.approvals.consume(wrong_cat, AC.DESTRUCTIVE_OP)
    with pytest.raises(sqlite3.DatabaseError, match="valid, consumed approval"):
        c.execute("UPDATE tasks SET status='in_progress', gate_approval_id=? WHERE id=?", (wrong_cat, t.id))
    row = c.execute("SELECT status, approval_category, gate_approval_id FROM tasks WHERE id=?", (t.id,)).fetchone()
    assert tuple(row) == ("assigned", "external_publish", None)
    # the sanctioned path still works afterwards
    assert o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=grant(o)).status == S.IN_PROGRESS


def test_revision_cycle_keeps_the_original_gate_but_revocation_blocks_restart(gated):
    o, t = gated
    ap = grant(o)
    o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=ap)
    o.tasks.transition(t.id, S.REVIEW, "human")
    o.tasks.transition(t.id, S.REVISION_REQUIRED, o.people.owner, "rework")
    assert o.tasks.transition(t.id, S.IN_PROGRESS, "human").gate_approval_id == ap      # still valid
    o.tasks.transition(t.id, S.REVIEW, "human")
    o.tasks.transition(t.id, S.REVISION_REQUIRED, o.people.owner, "again")
    o.approvals.revoke(ap, o.people.owner, "withdrawn mid-flight")
    with pytest.raises(ApprovalRequired):
        o.tasks.transition(t.id, S.IN_PROGRESS, "human")
    again = grant(o)
    assert o.tasks.transition(t.id, S.IN_PROGRESS, "human", approval_id=again).gate_approval_id == again


def test_workflow_generated_gated_stages_are_enforced_too(orch):
    from studioos.workflows.workflow_registry import WorkflowDefinition
    wf = WorkflowDefinition(id="GATED_FLOW", name="g", version="1.0.0", stages=[
        dict(id="publish", name="Publish", agent="marketing_agent", acceptance_criteria=["c"],
             approval_category="external_publish")])
    orch.workflow_registry.register(wf)
    p = orch.tasks.create_project("WF")
    run = orch.workflows.initialize("GATED_FLOW", p.id, orch.people.owner, mode="manual_execution")
    orch.workflows.start(run.id, orch.people.owner)
    with pytest.raises(ApprovalRequired):
        orch.workflows.begin_stage(run.id, "publish", orch.people.owner)
    ap = grant(orch)
    assert orch.workflows.begin_stage(run.id, "publish", orch.people.owner, approval_id=ap).status == S.IN_PROGRESS
    tid = orch.workflows.task_for_stage(run.id, "publish")
    with pytest.raises(sqlite3.DatabaseError):
        orch.conn.execute("UPDATE tasks SET approval_category=NULL WHERE id=?", (tid,))
