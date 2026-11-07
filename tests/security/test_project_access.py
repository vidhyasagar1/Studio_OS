"""Per-project authorization: explicit membership, five roles, separation from global studio roles."""
import sqlite3

import pytest

from studioos.core.exceptions import (AuthenticationError, ConflictError, NotFoundError, PermissionDenied,
                                      ValidationFailed)
from studioos.core.models import MemoryScope
from studioos.governance.project_access import CAPABILITIES, ROLES
from tests.conftest import PASSPHRASE

DENIED = (PermissionDenied, AuthenticationError)

# Expected capability table, written out independently of the implementation.
EXPECTED = {
    "viewer":   {"view"},
    "reviewer": {"view", "review"},
    "operator": {"view", "contribute", "operate", "execute"},
    "admin":    {"view", "contribute", "operate", "execute", "review", "admin"},
    "owner":    {"view", "contribute", "operate", "execute", "review", "admin", "own"},
}


def person(o, name, role="operator"):
    o.identity.create_operator(name, role, PASSPHRASE, o.people.owner)
    return o.identity.authenticate(name, PASSPHRASE)


@pytest.fixture
def strict(orch):
    """A members-only project created through the product path by the operator (who becomes its project owner)."""
    return orch.projects.create_project("Strict game", "d", orch.people.operator, genre="RPG")


def test_new_projects_are_members_only_and_creator_is_project_owner(orch, strict):
    assert strict.access_mode == "members" and strict.genre == "RPG"
    assert [(m.operator, m.role) for m in orch.access.members(strict.id)] == [("Oscar Operator", "owner")]
    assert orch.audit.query(action_prefix="project.access_mode_changed")[0].project_id == strict.id
    legacy = orch.tasks.create_project("Legacy")
    assert legacy.access_mode == "open"                       # pre-existing / internally created projects stay open


def test_capability_table_matches_the_specification():
    assert set(ROLES) == set(EXPECTED) and len(CAPABILITIES) == 7
    from studioos.governance.project_access import ROLE_CAPS
    assert {r: set(c) for r, c in ROLE_CAPS.items()} == EXPECTED


@pytest.mark.parametrize("role", ROLES)
def test_check_matches_the_table_for_every_role_and_capability(orch, strict, role):
    ann = person(orch, "Ann Member")
    orch.access.add_member(strict.id, "Ann Member", "viewer", orch.people.operator)
    if role != "viewer":
        orch.access.set_role(strict.id, "Ann Member", role, orch.people.operator)
    for cap in CAPABILITIES:
        allowed = orch.access.check(ann, strict.id, cap) is None
        assert allowed == (cap in EXPECTED[role]), (role, cap)


def test_non_members_are_denied_everywhere_by_default(orch, strict):
    outsider = person(orch, "Olga Outsider")                   # global operator, but not a member
    unity = orch.settings.unity_roots[0]
    calls = {
        "profile": lambda: orch.projects.update_profile(strict.id, outsider, genre="x"),
        "milestone": lambda: orch.projects.add_milestone(strict.id, "m", outsider),
        "mode": lambda: orch.projects.set_execution_mode(strict.id, "planning_only", outsider),
        "deliverable": lambda: orch.deliverables.create(strict.id, "qa_report", "t", outsider, content="x"),
        "gate": lambda: orch.quality.evaluate(strict.id, "design_completeness", outsider),
        "release": lambda: orch.releases.create(strict.id, "1.0.0", outsider),
        "unity_register": lambda: orch.unity_registry.register(strict.id, str(unity), outsider),
        "unity_inspect": lambda: orch.unity_registry.inspect(strict.id, outsider),
        "scheduler": lambda: orch.scheduler.run(strict.id, outsider),
        "status": lambda: orch.tasks.set_project_status(strict.id, "on_hold", outsider),
        "memory": lambda: orch.memory.retrieve(project_id=strict.id, principal=outsider),
        "plan_instantiate": lambda: orch.director.instantiate(
            orch.director.plan_objective(strict.id, "plan an rpg", principal=orch.identity.issue_system("test")), outsider),
    }
    for name, call in calls.items():
        with pytest.raises(PermissionDenied, match="not a member"):
            call()
    assert orch.deliverables.list(strict.id) == [] and orch.releases.list(strict.id) == []
    assert orch.tasks.get_project(strict.id).execution_mode == "supervised"
    assert orch.audit.query(project_id=strict.id, action_prefix="policy.production")           # denials are audited


def test_global_permission_is_still_required_on_top_of_membership(orch, strict):
    vera = orch.people.viewer                                   # global 'viewer': no operate permission
    orch.access.add_member(strict.id, "Vera Viewer", "owner", orch.people.owner)    # studio owner may administer
    assert orch.access.role_of(strict.id, "Vera Viewer") == "owner"
    with pytest.raises(PermissionDenied, match="lacks permission"):
        orch.projects.update_profile(strict.id, vera, genre="nope")


def test_each_project_role_unlocks_exactly_its_actions(orch, strict):
    ann = person(orch, "Ann Member")
    owner = orch.people.operator
    d = orch.deliverables.create(strict.id, "game_design_document", "GDD", owner, content="x" * 300)
    orch.deliverables.submit(d.id, owner)

    def set_role(r):
        if orch.access.role_of(strict.id, "Ann Member") is None:
            orch.access.add_member(strict.id, "Ann Member", "viewer", owner)
        orch.access.set_role(strict.id, "Ann Member", r, owner)

    set_role("viewer")
    for call in (lambda: orch.deliverables.create(strict.id, "qa_report", "v", ann, content="x"),
                 lambda: orch.deliverables.review(d.id, "approved", ann),
                 lambda: orch.projects.update_profile(strict.id, ann, genre="x")):
        with pytest.raises(PermissionDenied, match="role 'viewer' lacks"):
            call()
    set_role("reviewer")                                        # may review, may not create or operate
    with pytest.raises(PermissionDenied, match="role 'reviewer' lacks"):
        orch.deliverables.create(strict.id, "qa_report", "r", ann, content="x")
    with pytest.raises(PermissionDenied, match="role 'reviewer' lacks"):
        orch.projects.update_profile(strict.id, ann, genre="x")
    assert orch.deliverables.review(d.id, "approved", ann).status == "approved"
    set_role("operator")                                        # may contribute and operate, may not review or administer
    orch.deliverables.create(strict.id, "qa_report", "op", ann, content="x")
    orch.projects.update_profile(strict.id, ann, genre="Op genre")
    with pytest.raises(PermissionDenied, match="role 'operator' lacks"):
        orch.deliverables.request_revision_of_approved(d.id, ann, "why")
    with pytest.raises(PermissionDenied, match="role 'operator' lacks"):
        orch.access.add_member(strict.id, "Vera Viewer", "viewer", ann)
    set_role("admin")                                           # everything operational plus membership
    assert orch.deliverables.request_revision_of_approved(d.id, ann, "scope").status == "revision"
    orch.access.add_member(strict.id, "Vera Viewer", "viewer", ann)
    assert orch.access.role_of(strict.id, "Vera Viewer") == "viewer"


def test_cross_project_access_is_denied(orch):
    a = orch.projects.create_project("Game A", "", orch.people.operator)
    b = orch.projects.create_project("Game B", "", orch.people.approver)
    assert orch.access.role_of(a.id, "Alice Approver") is None
    with pytest.raises(PermissionDenied, match="not a member"):
        orch.projects.update_profile(a.id, orch.people.approver, genre="x")
    with pytest.raises(PermissionDenied, match="not a member"):
        orch.projects.update_profile(b.id, orch.people.operator, genre="x")
    assert orch.projects.update_profile(a.id, orch.people.operator, genre="mine").genre == "mine"
    assert orch.access.visible_project_ids(orch.people.operator, [a.id, b.id]) == [a.id]
    assert orch.access.visible_project_ids(orch.people.approver, [a.id, b.id]) == [b.id]
    assert orch.access.visible_project_ids(None, [a.id, b.id]) == []              # signed out: only open projects
    legacy = orch.tasks.create_project("Open one")
    assert orch.access.visible_project_ids(None, [a.id, legacy.id]) == [legacy.id]


def test_membership_changes_are_authorized_granular_and_audited(orch, strict):
    owner, ann, bob = orch.people.operator, person(orch, "Ann Member"), person(orch, "Bob Member")
    orch.access.add_member(strict.id, "Ann Member", "admin", owner)                 # an owner grants admin
    orch.access.add_member(strict.id, "Bob Member", "viewer", ann)                  # an admin grants viewer
    for role in ("admin", "owner"):                                                 # but not admin/owner
        with pytest.raises(PermissionDenied, match="needs a project owner"):
            orch.access.set_role(strict.id, "Bob Member", role, ann)
    with pytest.raises(PermissionDenied, match="needs a project owner"):
        orch.access.remove_member(strict.id, "Oscar Operator", ann)                 # nor touch an owner
    with pytest.raises(PermissionDenied, match="lacks 'project.manage_members'"):
        orch.access.add_member(strict.id, "Vera Viewer", "viewer", bob)             # a viewer cannot administer
    with pytest.raises(ConflictError):
        orch.access.add_member(strict.id, "Bob Member", "viewer", owner)
    with pytest.raises(NotFoundError):
        orch.access.add_member(strict.id, "Nobody Here", "viewer", owner)
    with pytest.raises(ValidationFailed):
        orch.access.add_member(strict.id, "Vera Viewer", "superuser", owner)
    for who in (orch.agent_principal("qa_engineer"), "Vidhya", None):
        with pytest.raises(DENIED):
            orch.access.add_member(strict.id, "Vera Viewer", "viewer", who)
    orch.access.set_role(strict.id, "Bob Member", "reviewer", ann)
    orch.access.remove_member(strict.id, "Bob Member", ann)
    assert orch.access.role_of(strict.id, "Bob Member") is None
    assert [(e["action"], e["operator"]) for e in orch.access.history(strict.id)] == [
        ("added", "Oscar Operator"), ("access_mode_changed", "*"), ("added", "Ann Member"), ("added", "Bob Member"),
        ("role_changed", "Bob Member"), ("removed", "Bob Member")]
    actions = [e.action for e in orch.audit.query(project_id=strict.id, action_prefix="project.member")]
    assert {"project.member_added", "project.member_role_changed", "project.member_removed",
            "project.membership_denied"} <= set(actions)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        orch.conn.execute("UPDATE project_member_events SET actor='x'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        orch.conn.execute("DELETE FROM project_member_events")


def test_a_project_always_keeps_an_owner(orch, strict):
    ann = person(orch, "Ann Member")
    owner = orch.people.operator
    with pytest.raises(ValidationFailed, match="at least one owner"):
        orch.access.remove_member(strict.id, "Oscar Operator", owner)
    with pytest.raises(ValidationFailed, match="at least one owner"):
        orch.access.set_role(strict.id, "Oscar Operator", "admin", owner)
    orch.access.add_member(strict.id, "Ann Member", "owner", owner)
    orch.access.set_role(strict.id, "Oscar Operator", "viewer", ann)                # now fine: Ann is an owner


def test_studio_administration_is_separate_from_project_membership(orch, strict):
    studio_owner = orch.people.owner                           # global owner, not a member of this project
    assert orch.access.role_of(strict.id, "Vidhya") is None
    for call in (lambda: orch.projects.update_profile(strict.id, studio_owner, genre="x"),
                 lambda: orch.deliverables.create(strict.id, "qa_report", "t", studio_owner, content="x"),
                 lambda: orch.scheduler.run(strict.id, studio_owner),
                 lambda: orch.memory.retrieve(project_id=strict.id, principal=studio_owner)):
        with pytest.raises(PermissionDenied, match="not a member"):
            call()
    orch.access.add_member(strict.id, "Vera Viewer", "viewer", studio_owner)         # but may administer membership
    assert orch.access.set_access_mode(strict.id, "open", studio_owner) == "open"
    assert orch.access.set_access_mode(strict.id, "members", studio_owner) == "members"


def test_access_mode_changes_need_a_project_owner_and_never_lock_everyone_out(orch):
    legacy = orch.tasks.create_project("Legacy")
    with pytest.raises(PermissionDenied, match="project owner or the studio owner"):
        orch.access.set_access_mode(legacy.id, "members", orch.people.operator)
    orch.access.set_access_mode(legacy.id, "members", orch.people.owner)
    assert orch.access.role_of(legacy.id, "Vidhya") == "owner"                        # caller became owner: no lock-out
    with pytest.raises(ValidationFailed):
        orch.access.set_access_mode(legacy.id, "everyone", orch.people.owner)


def test_agents_act_only_inside_projects_where_they_have_open_work(orch, strict):
    agent = orch.agent_principal("game_designer")
    with pytest.raises(PermissionDenied, match="no open task"):
        orch.deliverables.create(strict.id, "game_design_document", "Agent GDD", agent, content="x")
    t = orch.tasks.create_task(strict.id, "Write GDD", acceptance_criteria=["x"], assignee_agent_id="game_designer",
                               actor=orch.people.operator)
    d = orch.deliverables.create(strict.id, "game_design_document", "Agent GDD", agent, content="x", task_id=t.id)
    assert d.agent_id == "game_designer"
    assert "cannot 'operate'" in orch.access.check(agent, strict.id, "operate")
    with pytest.raises(PermissionDenied):                                                 # and no service lets it edit
        orch.projects.update_profile(strict.id, agent, genre="x")
    other = orch.projects.create_project("Other", "", orch.people.operator)
    with pytest.raises(PermissionDenied, match="no open task"):
        orch.deliverables.create(other.id, "game_design_document", "X", agent, content="x")   # no cross-project reach
    system = orch.identity.issue_system("ops")
    assert orch.access.check(system, strict.id, "execute") is None                    # trusted infrastructure


def test_forged_principals_cannot_gain_project_roles(orch, strict):
    from dataclasses import replace
    forged = replace(orch.people.viewer, id="Oscar Operator", role="operator")
    with pytest.raises(AuthenticationError):
        orch.projects.update_profile(strict.id, forged, genre="x")
    assert orch.access.check(forged, strict.id, "view") is not None


def test_membership_requires_active_operators_and_follows_deactivation_of_global_rights(orch, strict):
    ann = person(orch, "Ann Member")
    orch.access.add_member(strict.id, "Ann Member", "operator", orch.people.operator)
    orch.projects.update_profile(strict.id, ann, genre="ok")
    orch.identity.deactivate_operator("Ann Member", orch.people.owner)
    with pytest.raises(AuthenticationError):                                              # session no longer valid
        orch.projects.update_profile(strict.id, ann, genre="after")
    with pytest.raises(NotFoundError):
        orch.access.add_member(strict.id, "Ann Member", "viewer", orch.people.operator)
