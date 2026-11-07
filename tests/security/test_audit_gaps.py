"""Defect-fix audit: scheduler/director project access, recovery never repeats uncertain work, provider readiness leaks no secret."""
import json

import pytest
from pydantic import SecretStr

from studioos.core.exceptions import AuthenticationError, PermissionDenied, ValidationFailed
from studioos.core.models import TaskStatus as S
from tests.conftest import PASSPHRASE

DENIED = (PermissionDenied, AuthenticationError)
KEY = "sk" + "-" + "q" * 32          # built at runtime: no key-shaped literal in the repo


def person(o, name, role="operator"):
    o.identity.create_operator(name, role, PASSPHRASE, o.people.owner)
    return o.identity.authenticate(name, PASSPHRASE)


@pytest.fixture
def strict(orch):
    return orch.projects.create_project("Audit game", "d", orch.people.operator, genre="RPG")


def running_task(o, project_id, idempotent=True):
    t = o.tasks.create_task(project_id, "Work", acceptance_criteria=["x"], assignee_agent_id="game_designer",
                            actor=o.people.operator)
    o.tasks.submit(t.id, o.people.operator)
    o.tasks.refresh(project_id, o.people.operator)
    o.tasks.transition(t.id, S.IN_PROGRESS, o.people.operator)
    return t


# ------------------------------------------------------------- scheduler / director infrastructure
def test_scheduler_and_director_reads_enforce_membership_when_given_a_principal(orch, strict):
    outsider = person(orch, "Olive Outsider")
    member = person(orch, "Mia Member")
    orch.access.add_member(strict.id, "Mia Member", "viewer", orch.people.operator)
    for who in (outsider, orch.agent_principal("game_designer")):
        with pytest.raises(DENIED):
            orch.scheduler.preview(strict.id, principal=who)
        with pytest.raises(DENIED):
            orch.director.plan_objective(strict.id, "make a game", principal=who)
    assert orch.scheduler.preview(strict.id, principal=member) == []
    assert orch.director.plan_objective(strict.id, "make a game", principal=member).project_id == strict.id
    with pytest.raises(DENIED):
        orch.scheduler.preview(strict.id, principal="Mia Member")                   # a name is not an identity


def test_scheduler_run_and_director_instantiate_need_project_roles(orch, strict):
    outsider = person(orch, "Olive Outsider")
    viewer = person(orch, "Vic Viewer")
    orch.access.add_member(strict.id, "Vic Viewer", "viewer", orch.people.operator)
    plan = orch.director.plan_objective(strict.id, "studio pipeline", "RPG_STUDIO_PIPELINE",
                                        principal=orch.identity.issue_system("test"))
    for who in (outsider, viewer):
        with pytest.raises(DENIED):
            orch.director.instantiate(plan, who, "manual_execution")
        with pytest.raises(DENIED):
            orch.scheduler.run(strict.id, who)
    for agent in ("game_designer", "ceo_studio_director"):
        with pytest.raises(DENIED):
            orch.scheduler.run(strict.id, orch.agent_principal(agent))
    with pytest.raises(DENIED):
        orch.scheduler.run(strict.id, None)


def test_autonomous_tick_is_not_available_outside_bounded_local(orch, strict):
    with pytest.raises(PermissionDenied, match="bounded_local"):
        orch.scheduler.autonomous_tick(strict.id)
    with pytest.raises(PermissionDenied, match="local providers"):
        orch.scheduler.autonomous_tick(strict.id, provider="external_api")


# ------------------------------------------------------------- recovery safety
def test_scheduler_never_reruns_a_failed_or_interrupted_task_by_itself(orch, strict):
    t = running_task(orch, strict.id)
    ex = orch.executions.schedule(t.id, "deterministic", orch.people.operator)       # interrupted, outcome unknown
    items = {i["task_id"]: i for i in orch.scheduler.preview(strict.id, principal=orch.identity.issue_system("test"))}
    assert t.id not in items or not items[t.id]["eligible"]
    before = orch.executions.get(ex.id).status.value
    orch.recovery.stalled_tasks(strict.id, minutes=0)                                 # detection only, never acts
    assert orch.executions.get(ex.id).status.value == before == "scheduled"           # nothing was touched or retried


def test_abandoning_unfinished_work_is_audited_and_needs_confirmation(orch, strict):
    t = running_task(orch, strict.id)
    ex = orch.executions.schedule(t.id, "deterministic", orch.people.operator)
    with pytest.raises(ValidationFailed):
        orch.recovery.resume(t.id, orch.people.operator, "crashed")
    assert orch.executions.get(ex.id).status.value == "scheduled"
    out = orch.recovery.resume(t.id, orch.people.operator, "crashed mid-run", confirm_not_executed=True)
    assert out["execution_ids"] == [ex.id]
    events = orch.audit.query(action_prefix="execution.abandoned")
    assert events, "abandonment must leave an audit record"
    assert len(events) == 1 and events[0].actor == orch.people.operator.id and events[0].entity_id == str(ex.id)
    assert "crashed mid-run" in json.dumps([e.details for e in events], default=str)


def test_retry_limit_is_enforced_and_confirmation_never_defaults(orch, strict):
    t = orch.tasks.create_task(strict.id, "Flaky", acceptance_criteria=["x"], assignee_agent_id="game_designer",
                               actor=orch.people.operator)
    orch.tasks.submit(t.id, orch.people.operator)
    orch.tasks.refresh(strict.id, orch.people.operator)
    orch.tasks.transition(t.id, S.IN_PROGRESS, orch.people.operator)
    orch.tasks.transition(t.id, S.FAILED, orch.people.operator, "boom")
    orch.recovery.record_failure(t.id, "timed out", False)
    with pytest.raises(ValidationFailed):
        orch.recovery.resume(t.id, orch.people.operator, "just retry")                 # non-idempotent, unconfirmed
    assert orch.tasks.for_component("test").get_task(t.id).status is S.FAILED
    for i in range(3):
        orch.recovery.resume(t.id, orch.people.operator, f"verified {i}", confirm_not_executed=True)
        orch.tasks.refresh(strict.id, orch.people.operator)
        orch.tasks.transition(t.id, S.IN_PROGRESS, orch.people.operator)
        orch.tasks.transition(t.id, S.FAILED, orch.people.operator, "again")
        orch.recovery.record_failure(t.id, "timed out", False)
    with pytest.raises(ValidationFailed):
        orch.recovery.resume(t.id, orch.people.operator, "one more", confirm_not_executed=True)


def test_recovery_actions_need_project_roles(orch, strict):
    outsider = person(orch, "Olive Outsider")
    t = running_task(orch, strict.id)
    for who in (outsider, orch.agent_principal("game_designer")):
        with pytest.raises(DENIED):
            orch.recovery.resume(t.id, who, "try", confirm_not_executed=True)


# ------------------------------------------------------------- provider readiness
def test_readiness_audit_and_refusals_never_contain_the_key(orch, strict):
    orch.settings.anthropic_api_key = SecretStr(KEY)
    orch.settings.external_api_enabled = True
    ready = orch.provider_activation.readiness("external_api", strict.id)
    assert KEY not in json.dumps(ready, default=str) and ready["ready"] is False
    out = orch.provider_activation.request_activation("external_api", strict.id, orch.people.operator, "need drafts")
    with pytest.raises(PermissionDenied) as e:
        orch.provider_activation.activate("external_api", strict.id, orch.people.owner,
                                          out["activation_approval_id"], out["data_transfer_approval_id"])
    assert KEY not in str(e.value)
    dump = json.dumps([(a.action, a.details, a.result) for a in orch.audit.query(limit=500)],
                      default=str)
    assert KEY not in dump and KEY[3:12] not in dump
    assert KEY not in repr(orch.settings) and KEY not in json.dumps(orch.providers.get("external_api").status().value)


def test_the_legacy_placeholder_and_local_providers_can_never_be_activated(orch, strict):
    from studioos.providers import activation
    assert activation.CLIENT_IMPLEMENTED["external_api"] is False                  # the generic placeholder has no client
    for name in ("external_api", "local_model"):
        with pytest.raises(PermissionDenied):
            orch.provider_activation.activate(name, strict.id, orch.people.owner, 1, 2)
    assert orch.providers.get("external_api").status().value == "DISABLED"
