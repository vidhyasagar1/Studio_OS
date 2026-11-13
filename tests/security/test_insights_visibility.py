"""Backend authorization of the dashboard read models. Each of these read through a trusted internal view and used to return data
of every project to every caller (the Board, Overview/Scheduler 'next actions', Agents 'current task', Approvals)."""
from datetime import timedelta

import pytest

from studioos.core.models import ActionCategory, TaskStatus as S
from tests.conftest import PASSPHRASE


def person(o, name, role="operator"):
    o.identity.create_operator(name, role, PASSPHRASE, o.people.owner)
    return o.identity.authenticate(name, PASSPHRASE)


@pytest.fixture
def world(orch):
    o = orch
    op = o.people.operator
    secret = o.projects.create_project("Secret Studio", "d", op)                       # members-only, operator is the owner
    legacy = o.tasks.create_project("Legacy Open")                                     # legacy OPEN project
    mk = lambda pid, title: o.tasks.create_task(pid, title, "d", acceptance_criteria=["c"], actor=op)
    hidden = mk(secret.id, "HIDDEN-PENDING"); o.tasks.submit(hidden.id, op)
    busy = mk(secret.id, "HIDDEN-INPROGRESS"); o.tasks.submit(busy.id, op); o.tasks.assign(busy.id, "game_designer", op)
    o.tasks.refresh(secret.id, op); o.tasks.transition(busy.id, S.IN_PROGRESS, op)
    shown = mk(legacy.id, "LEGACY-PENDING"); o.tasks.submit(shown.id, op); o.tasks.assign(shown.id, "game_designer", op)
    o.tasks.refresh(legacy.id, op)
    ready = mk(secret.id, "HIDDEN-ASSIGNED"); o.tasks.submit(ready.id, op); o.tasks.assign(ready.id, "narrative_designer", op)
    o.tasks.refresh(secret.id, op)
    ap = o.approvals.request(ActionCategory.DESTRUCTIVE_OP, "HIDDEN-APPROVAL", op, project_id=secret.id)
    studio_wide = o.approvals.request(ActionCategory.DESTRUCTIVE_OP, "STUDIO-WIDE-APPROVAL", op)
    outsider = person(o, "Olive Outsider", "viewer")
    return o, op, outsider, secret, legacy


def titles(items):
    return {t.title for t in items}


def test_task_board_is_filtered_by_project_membership(world):
    o, op, outsider, secret, legacy = world
    flat = lambda b: {t.title for col in b.values() for t in col}
    assert flat(o.insights.task_board(None)) == {"LEGACY-PENDING"}                    # signed out: legacy open project only
    assert flat(o.insights.task_board(outsider)) == {"LEGACY-PENDING"}
    assert {"HIDDEN-PENDING", "HIDDEN-INPROGRESS", "LEGACY-PENDING", "HIDDEN-ASSIGNED"} <= flat(o.insights.task_board(op))
    assert flat(o.insights.task_board(outsider, project_id=secret.id)) == set()      # asking for the secret project explicitly


def test_next_actions_are_filtered(world):
    o, op, outsider, secret, legacy = world
    assert titles(o.insights.next_actions(None)) <= {"LEGACY-PENDING"}
    assert titles(o.insights.next_actions(outsider)) <= {"LEGACY-PENDING"}
    assert "HIDDEN-ASSIGNED" in titles(o.insights.next_actions(op)), "a member must see actionable work of their project"
    assert "HIDDEN-ASSIGNED" in titles(o.scheduler.next_actions(limit=50)), "the unfiltered scheduler would have leaked it"


def test_workforce_hides_task_titles_counts_and_execution_history(world):
    o, op, outsider, secret, legacy = world
    row = lambda who: next(r for r in o.insights.workforce(who) if r["id"] == "game_designer")
    assert row(None)["current_task"] == "" and row(None)["open_tasks"] == 1       # only the legacy open project's task counts
    assert row(outsider)["current_task"] == "" and row(outsider)["open_tasks"] == 1
    assert "HIDDEN-INPROGRESS" in row(op)["current_task"] and row(op)["open_tasks"] == 2


def test_project_agents_needs_view_access(world):
    o, op, outsider, secret, legacy = world
    assert o.insights.project_agents(secret.id, None) == []
    assert o.insights.project_agents(secret.id, outsider) == []
    assert o.insights.project_agents(secret.id, op) == [{"agent": "game_designer", "open_tasks": 1}, {"agent": "narrative_designer", "open_tasks": 1}]


def test_approvals_are_not_listed_to_signed_out_visitors_or_non_members(world):
    o, op, outsider, secret, legacy = world
    subjects = lambda who: {a.subject for a in o.insights.pending_approvals(who)}
    assert subjects(None) == set()                                                    # signed out: nothing, not even studio-wide
    assert subjects(outsider) == {"STUDIO-WIDE-APPROVAL"}                             # signed in, not a member: studio-wide only
    assert subjects(op) == {"STUDIO-WIDE-APPROVAL", "HIDDEN-APPROVAL"}
    assert o.insights.approvals(None) == []


def test_demo_data_is_members_only_so_signed_out_visitors_cannot_read_it(orch):
    demo = orch.seed_demo(orch.people.owner)
    assert orch.access.access_mode(demo.id) == "members"
    assert demo.id not in orch.insights.visible_project_ids(None)
    assert demo.id not in orch.insights.visible_project_ids(person(orch, "Dee Stranger", "viewer"))
    assert demo.id in orch.insights.visible_project_ids(orch.people.owner)            # the operator who loaded it still sees it
    assert {t.title for col in orch.insights.task_board(None).values() for t in col} == set()


def test_a_revoked_or_expired_session_is_no_longer_authenticated(orch):
    ident = orch.identity
    p = person(orch, "Sam Session", "operator")
    assert ident.is_valid(p)
    ident.revoke_session(p)
    assert not ident.is_valid(p)                                                      # logout is enforced server-side
    p2 = person(orch, "Eve Expiry", "operator")
    real_clock = ident.clock
    ident.clock = lambda: real_clock() + timedelta(minutes=ident.session_ttl_minutes + 1)
    try:
        assert not ident.is_valid(p2), "an expired session must be refused"
    finally:
        ident.clock = real_clock
    assert ident.is_valid(p2)


def test_a_forged_principal_is_not_authenticated(orch):
    from dataclasses import replace
    p = orch.people.viewer
    assert not orch.identity.is_valid(replace(p, role="owner"))                       # role tampering breaks the signature
    assert not orch.identity.is_valid(replace(p, id="Vidhya"))
    assert not orch.identity.is_valid("Vidhya")
    assert not orch.identity.is_valid(None)
