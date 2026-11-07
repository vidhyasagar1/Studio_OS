"""Phase 9: the controlled administrative transition of a legacy 'open' project to 'members' (and legacy behaviour until then)."""
import pytest

from studioos.core.exceptions import AuthenticationError, PermissionDenied, ValidationFailed
from tests.conftest import PASSPHRASE

DENIED = (PermissionDenied, AuthenticationError)


def person(o, name, role="operator"):
    o.identity.create_operator(name, role, PASSPHRASE, o.people.owner)
    return o.identity.authenticate(name, PASSPHRASE)


@pytest.fixture
def legacy(orch):
    proj = orch.tasks.create_project("Legacy game")
    task = orch.tasks.create_task(proj.id, "Existing work", acceptance_criteria=["x"], assignee_agent_id="game_designer")
    return orch, proj, task


def test_legacy_projects_stay_open_and_are_listed_for_the_administrator(legacy):
    o, p, _ = legacy
    assert p.access_mode == "open" and {"project_id": p.id, "name": "Legacy game"} in o.access.open_projects()
    assert o.tasks.get_task(legacy[2].id).id == legacy[2].id                      # nothing silently changed
    modern = o.projects.create_project("Modern", "", o.people.operator)
    assert modern.id not in [x["project_id"] for x in o.access.open_projects()]


def test_the_dry_run_reports_who_would_lose_access_and_changes_nothing(legacy):
    o, p, _ = legacy
    rep = o.access.transition_report(p.id)
    assert rep["mode"] == "open" and "Oscar Operator" in rep["would_lose_access"] and "Vidhya" in rep["studio_owners_without_membership"]
    assert rep["agents_with_open_tasks"] == ["game_designer"] and rep["members"] == {}
    dry = o.access.transition_to_members(p.id, o.people.owner, {"Oscar Operator": "operator"})
    assert dry["applied"] is False and dry["proposed_members"] == {"Oscar Operator": "operator"}
    assert o.access.access_mode(p.id) == "open" and o.access.members(p.id) == []


def test_the_confirmed_transition_is_atomic_audited_and_enforced_afterwards(legacy):
    o, p, task = legacy
    owner, op, viewer = o.people.owner, o.people.operator, o.people.viewer
    out = o.access.transition_to_members(p.id, owner, {"Oscar Operator": "operator", "Vera Viewer": "viewer"}, confirm=True)
    assert out["applied"] is True and o.access.access_mode(p.id) == "members"
    roles = {m.operator: m.role for m in o.access.members(p.id)}
    assert roles == {"Oscar Operator": "operator", "Vera Viewer": "viewer", "Vidhya": "owner"}      # the caller became owner
    assert o.tasks.get_task(task.id, op).id == task.id and o.tasks.get_task(task.id, viewer).id == task.id
    o.tasks.add_comment(task.id, "still works", op)
    with pytest.raises(DENIED):
        o.tasks.add_comment(task.id, "viewers read only", viewer)
    approver = o.people.approver                                                                   # not listed: lost access
    with pytest.raises(DENIED):
        o.tasks.get_task(task.id, approver)
    with pytest.raises(DENIED):
        o.tasks.get_task(task.id)                                                                  # anonymous: refused now
    e = o.audit.query(action_prefix="project.transition_to_members")[0]
    assert e.project_id == p.id and e.actor == owner.id and "Alice Approver" in e.details["lost_access"]
    assert {h["action"] for h in o.access.history(p.id)} >= {"added", "access_mode_changed"}


def test_only_a_project_owner_or_the_studio_owner_may_transition(legacy):
    o, p, _ = legacy
    for who in (o.people.operator, o.people.approver, o.people.viewer, o.agent_principal("game_designer"), "Vidhya", None):
        with pytest.raises(DENIED):
            o.access.transition_to_members(p.id, who, confirm=True)
    assert o.access.access_mode(p.id) == "open"
    # a project owner (member with the owner role) may, even without being the studio owner
    p2 = o.tasks.create_project("Second legacy")
    o.access.add_member(p2.id, "Oscar Operator", "owner", o.people.owner)                           # owner member of an open project
    out = o.access.transition_to_members(p2.id, o.people.operator, confirm=True)
    assert out["applied"] and o.access.access_mode(p2.id) == "members"
    with pytest.raises(ValidationFailed, match="already members-only"):
        o.access.transition_to_members(p2.id, o.people.operator, confirm=True)


def test_an_invalid_plan_changes_nothing(legacy):
    from studioos.core.exceptions import NotFoundError
    o, p, _ = legacy
    history_before = len(o.access.history(p.id))
    with pytest.raises(NotFoundError):
        o.access.transition_to_members(p.id, o.people.owner, {"Nobody Here": "operator"}, confirm=True)
    with pytest.raises(ValidationFailed, match="role must be"):
        o.access.transition_to_members(p.id, o.people.owner, {"Oscar Operator": "emperor"}, confirm=True)
    assert o.access.access_mode(p.id) == "open" and o.access.members(p.id) == [] and len(o.access.history(p.id)) == history_before


def test_a_failure_in_the_middle_rolls_everything_back(legacy, monkeypatch):
    o, p, _ = legacy
    real = o.access.set_access_mode

    def boom(*a, **k):
        raise ValidationFailed("simulated failure while switching the mode")
    monkeypatch.setattr(o.access, "set_access_mode", boom)
    with pytest.raises(ValidationFailed, match="simulated"):
        o.access.transition_to_members(p.id, o.people.owner, {"Oscar Operator": "operator"}, confirm=True)
    monkeypatch.setattr(o.access, "set_access_mode", real)
    assert o.access.access_mode(p.id) == "open" and o.access.members(p.id) == []                     # the added member was rolled back
