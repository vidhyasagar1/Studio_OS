"""Phase 9: recovery safety - database interruption, partial execution, repeated requests, restart behaviour, authorization.
Nothing is ever repeated automatically; ambiguous outcomes need explicit human confirmation."""
import pytest

from studioos.core.exceptions import AuthenticationError, PermissionDenied, ValidationFailed
from studioos.core.models import ApprovalStatus, ActionCategory, TaskStatus as S

DENIED = (PermissionDenied, AuthenticationError)


@pytest.fixture
def world(orch):
    proj = orch.projects.create_project("Recovery", "d", orch.people.operator)
    op = orch.people.operator

    def running(title="Work"):
        t = orch.tasks.create_task(proj.id, title, acceptance_criteria=["x"], assignee_agent_id="game_designer", actor=op)
        orch.tasks.submit(t.id, op)
        orch.tasks.refresh(proj.id, op)
        orch.tasks.transition(t.id, S.IN_PROGRESS, op)
        return t

    def failed(title="Flaky", idempotent=True):
        t = running(title)
        orch.tasks.transition(t.id, S.FAILED, op, "boom")
        orch.recovery.record_failure(t.id, "timed out", idempotent)
        return t
    return orch, proj, running, failed


def test_a_database_failure_during_resume_leaves_the_execution_untouched(world, monkeypatch):
    o, proj, running, _ = world
    t = running()
    e1 = o.executions.schedule(t.id, "deterministic", o.people.operator)

    def interrupted(*args, **kwargs):
        raise RuntimeError("simulated database interruption")
    monkeypatch.setattr(o.recovery, "checkpoint", interrupted)          # the write that follows the abandon fails
    with pytest.raises(RuntimeError, match="simulated"):
        o.recovery.resume(t.id, o.people.operator, "crashed", confirm_not_executed=True)
    assert o.executions.get(e1.id).status.value == "scheduled"           # the abandon was rolled back with it
    assert not [x for x in o.audit.query(action_prefix="execution.abandoned") if x.entity_id == str(e1.id)]
    monkeypatch.undo()
    assert o.recovery.resume(t.id, o.people.operator, "crashed", confirm_not_executed=True)["execution_ids"] == [e1.id]


def test_a_failure_inside_a_governed_transaction_rolls_everything_back(orch, monkeypatch):
    ap = orch.approvals.request(ActionCategory.DESTRUCTIVE_OP, "rm", orch.people.approver)
    real = orch.audit.log

    def failing(actor, action, *a, **k):
        if action == "approval.approved":
            raise RuntimeError("simulated database interruption")
        return real(actor, action, *a, **k)
    monkeypatch.setattr(orch.audit, "log", failing)
    with pytest.raises(RuntimeError, match="simulated"):
        orch.approvals.decide(ap.id, True, orch.people.owner)
    monkeypatch.setattr(orch.audit, "log", real)
    assert orch.approvals.get(ap.id).status is ApprovalStatus.PENDING             # the decision did not half-apply
    assert orch.approvals.decide(ap.id, True, orch.people.owner).status is ApprovalStatus.APPROVED


def test_repeated_requests_do_not_repeat_the_action(world):
    o, proj, running, failed = world
    t = failed()
    assert o.recovery.resume(t.id, o.people.operator, "network was down")["action"] == "retried"
    with pytest.raises(ValidationFailed):                                           # the same request again: nothing to retry
        o.recovery.resume(t.id, o.people.operator, "network was down")
    r = running("Interrupted")
    ex = o.executions.schedule(r.id, "deterministic", o.people.operator)
    assert o.recovery.resume(r.id, o.people.operator, "crash", confirm_not_executed=True)["execution_ids"] == [ex.id]
    with pytest.raises(ValidationFailed, match="nothing to resume"):
        o.recovery.resume(r.id, o.people.operator, "crash", confirm_not_executed=True)
    assert len(o.executions.list_for_task(r.id)) == 1                                # no new execution was created


def test_restart_recovery_reports_unfinished_work_but_never_reruns_it(world):
    o, proj, running, _ = world
    t = running()
    ex = o.executions.schedule(t.id, "deterministic", o.people.operator)
    before = len(o.executions.list_for_task(t.id))
    report = o.recover_after_restart()
    assert report["runtime"] is not None
    assert o.executions.get(ex.id).status.value == "scheduled" and len(o.executions.list_for_task(t.id)) == before
    assert o.tasks.for_component("test").get_task(t.id).status is S.IN_PROGRESS
    assert any(w["task_id"] == t.id for w in o.recovery.partial_work(proj.id))          # surfaced for a human, not re-run
    o.recover_after_restart()                                                           # idempotent
    assert len(o.executions.list_for_task(t.id)) == before


def test_non_idempotent_failures_stay_failed_until_a_human_confirms(world):
    o, proj, running, failed = world
    t = failed("Sent mail", idempotent=False)
    assert "not idempotent" in o.recovery.inspect_failed_task(t.id)["advice"]
    with pytest.raises(ValidationFailed, match="idempotent"):
        o.recovery.resume(t.id, o.people.operator, "retry please")
    assert o.tasks.for_component("test").get_task(t.id).status is S.FAILED
    assert o.recovery.resume(t.id, o.people.operator, "verified it did not go out", confirm_not_executed=True)["action"] == "retried"


def test_recovery_actions_need_project_rights(world):
    o, proj, running, failed = world
    t = failed()
    out = o.identity.create_operator("Rita Recovery", "operator", "correct horse battery", o.people.owner)
    outsider = o.identity.authenticate("Rita Recovery", "correct horse battery")
    for who in (outsider, o.people.viewer, o.agent_principal("game_designer"), "Vidhya", None):
        for call in (lambda: o.recovery.retry_task(t.id, who), lambda: o.recovery.cancel_task(t.id, who, "x"),
                     lambda: o.recovery.resume(t.id, who, "x")):
            with pytest.raises(DENIED):
                call()
    assert o.tasks.for_component("test").get_task(t.id).status is S.FAILED and out.role == "operator"
