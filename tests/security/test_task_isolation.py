"""TaskManager project isolation at the service boundary (no dashboard filtering involved).
Every denial below is a call straight into the service with a verified identity."""
from dataclasses import replace

import pytest

from studioos.core.exceptions import AuthenticationError, PermissionDenied, ValidationFailed
from studioos.core.models import TaskPriority, TaskStatus as S
from tests.conftest import PASSPHRASE

DENIED = (PermissionDenied, AuthenticationError)


def person(o, name, role="operator"):
    o.identity.create_operator(name, role, PASSPHRASE, o.people.owner)
    return o.identity.authenticate(name, PASSPHRASE)


class World:
    """Two members-only projects (A, B) with their own owners, a task in each, plus members in A with every role."""

    def __init__(self, o):
        self.o = o
        self.infra = o.tasks.for_component("test")                # trusted in-process view (verified system principal)
        self.owner_a = o.people.operator                                          # creator of A -> project owner
        self.owner_b = person(o, "Bea Builder")
        self.a = o.projects.create_project("Project A", "d", self.owner_a)
        self.b = o.projects.create_project("Project B", "d", self.owner_b)
        self.viewer = person(o, "Vic Viewer", "viewer")
        self.reviewer = o.people.approver                                         # global approver, reviewer role in A
        self.operator = person(o, "Opal Operator")
        self.outsider = person(o, "Olive Outsider")
        for who, role in ((self.viewer, "viewer"), (self.reviewer, "reviewer"), (self.operator, "operator")):
            o.access.add_member(self.a.id, who.id, role, self.owner_a)
        self.ta = self.mk(self.a, self.owner_a, "game_designer", "A task")
        self.tb = self.mk(self.b, self.owner_b, "game_designer", "B task")

    def mk(self, project, actor, agent, title):
        t = self.o.tasks.create_task(project.id, title, acceptance_criteria=["x"], assignee_agent_id=agent, actor=actor)
        self.o.tasks.submit(t.id, actor)
        self.o.tasks.refresh(project.id, actor)
        return self.infra.get_task(t.id)

    def unchanged(self, task):
        now = self.infra.get_task(task.id)
        assert (now.title, now.status, now.priority, now.assignee_agent_id, now.result, now.archived_at) == \
               (task.title, task.status, task.priority, task.assignee_agent_id, task.result, task.archived_at)
        assert self.infra.comments(task.id) == [] and self.infra.deliverables(task.id) == []


@pytest.fixture
def w(orch):
    return World(orch)


def mutations(o, task, other_task, who):
    """Every mutating TaskManager entry point, bound to `task`; each must raise for an unauthorized `who`."""
    tm = o.tasks
    return {
        "update_task": lambda: tm.update_task(task.id, who, title="pwned"),
        "set_priority": lambda: tm.set_priority(task.id, TaskPriority.CRITICAL, who),
        "set_result": lambda: tm.set_result(task.id, "forged result", who),
        "assign": lambda: tm.assign(task.id, "qa_engineer", who),
        "reassign": lambda: tm.reassign(task.id, "qa_engineer", who, "because"),
        "submit": lambda: tm.submit(task.id, who),
        "transition": lambda: tm.transition(task.id, S.IN_PROGRESS, who, "go"),
        "add_comment": lambda: tm.add_comment(task.id, "hello", who),
        "attach_deliverable": lambda: tm.attach_deliverable(task.id, "n", "ref", who),
        "add_dependency": lambda: tm.add_dependency(task.id, other_task.id, who),
        "remove_dependency": lambda: tm.remove_dependency(task.id, other_task.id, who),
        "archive_task": lambda: tm.archive_task(task.id, who, "cleanup"),
        "delete_task": lambda: tm.delete_task(task.id, who, 1),
        "create_task": lambda: tm.create_task(task.project_id, "injected", acceptance_criteria=["x"], actor=who),
        "refresh": lambda: tm.refresh(task.project_id, who),
    }


def reads(o, task, who):
    tm = o.tasks
    return {
        "get_task": lambda: tm.get_task(task.id, who),
        "list_tasks": lambda: tm.list_tasks(project_id=task.project_id, principal=who),
        "search": lambda: tm.search("task", project_id=task.project_id, principal=who),
        "history": lambda: tm.history(task.id, who),
        "comments": lambda: tm.comments(task.id, who),
        "deliverables": lambda: tm.deliverables(task.id, who),
        "readiness": lambda: tm.readiness(task.id, who),
        "dependency_graph": lambda: tm.dependency_graph(task.project_id, who),
        "waiting_approval": lambda: tm.waiting_approval(task.project_id, who),
    }


# ------------------------------------------------------------------ project A user vs project B task
def test_member_of_a_cannot_read_a_task_of_b(w):
    for name, call in reads(w.o, w.tb, w.owner_a).items():
        with pytest.raises(DENIED):
            call()
    assert [t.id for t in w.o.tasks.list_tasks(principal=w.owner_a)] == [w.ta.id]       # unfiltered listing sees only A


def test_member_of_a_cannot_modify_a_task_of_b(w):
    other = w.mk(w.b, w.owner_b, "game_designer", "B second")
    for name, call in mutations(w.o, w.tb, other, w.owner_a).items():
        with pytest.raises(DENIED):
            call()
    w.unchanged(w.tb)
    assert [t.id for t in w.infra.list_tasks(project_id=w.b.id)] == [w.tb.id, other.id]    # nothing created or removed


def test_the_same_person_keeps_each_project_separate_but_works_in_both_when_a_member(w):
    w.o.access.add_member(w.b.id, w.owner_a.id, "operator", w.owner_b)
    assert w.o.tasks.get_task(w.tb.id, w.owner_a).id == w.tb.id
    w.o.tasks.add_comment(w.tb.id, "visiting", w.owner_a)
    w.o.access.remove_member(w.b.id, w.owner_a.id, w.owner_b)
    with pytest.raises(DENIED):
        w.o.tasks.get_task(w.tb.id, w.owner_a)                                            # membership removal is immediate
    with pytest.raises(DENIED):
        w.o.tasks.add_comment(w.tb.id, "again", w.owner_a)


# ------------------------------------------------------------------ roles
def test_viewer_reads_but_cannot_modify_tasks(w):
    for name, call in reads(w.o, w.ta, w.viewer).items():
        call()
    for name, call in mutations(w.o, w.ta, w.mk(w.a, w.owner_a, "game_designer", "A second"), w.viewer).items():
        with pytest.raises(DENIED):
            call()
    w.unchanged(w.ta)


def test_reviewer_reads_and_reviews_but_cannot_operate_or_edit(w):
    o = w.o
    for name, call in reads(o, w.ta, w.reviewer).items():
        call()
    second = w.mk(w.a, w.owner_a, "game_designer", "A second")
    for name, call in mutations(o, w.ta, second, w.reviewer).items():
        with pytest.raises(DENIED):
            call()
    w.unchanged(w.ta)
    o.tasks.transition(w.ta.id, S.IN_PROGRESS, w.operator)
    o.tasks.transition(w.ta.id, S.REVIEW, w.operator)
    with pytest.raises(DENIED):                                                           # the operator role lacks 'review'
        o.tasks.transition(w.ta.id, S.COMPLETED, w.operator)
    assert o.tasks.transition(w.ta.id, S.COMPLETED, w.reviewer).status is S.COMPLETED     # reviewer decides the review


def test_operator_role_can_work_but_not_change_governance_or_membership(w):
    o = w.o
    o.tasks.update_task(w.ta.id, w.operator, title="renamed")
    o.tasks.add_comment(w.ta.id, "note", w.operator)
    o.tasks.set_priority(w.ta.id, TaskPriority.HIGH, w.operator)
    from studioos.core.models import ActionCategory
    with pytest.raises(DENIED):
        o.tasks.set_approval_requirement(w.ta.id, ActionCategory.DESTRUCTIVE_OP, w.operator, "tighten")


def test_set_approval_requirement_is_project_checked_for_the_global_owner_too(w):
    from studioos.core.models import ActionCategory
    o = w.o
    with pytest.raises(DENIED):                                                   # studio ownership is not project membership
        o.tasks.set_approval_requirement(w.tb.id, ActionCategory.DESTRUCTIVE_OP, o.people.owner, "tighten")
    o.access.add_member(w.b.id, o.people.owner.id, "admin", w.owner_b)            # the project owner makes them a project admin
    assert o.tasks.set_approval_requirement(w.tb.id, ActionCategory.DESTRUCTIVE_OP, o.people.owner, "tighten") \
        .approval_category is ActionCategory.DESTRUCTIVE_OP
    with pytest.raises(DENIED):
        o.tasks.set_approval_requirement(w.tb.id, None, w.owner_a, "weaken from another project")


# ------------------------------------------------------------------ agents
def test_agent_cannot_touch_an_unassigned_or_foreign_task(w):
    o = w.o
    qa = o.agent_principal("qa_engineer")                                                 # nothing assigned to qa anywhere
    for name, call in {**reads(o, w.ta, qa), **mutations(o, w.ta, w.tb, qa)}.items():
        if name in ("create_task", "refresh"):
            continue                                                                       # project-level, covered below
        with pytest.raises(DENIED):
            call()
    w.unchanged(w.ta)
    assert o.tasks.list_tasks(principal=qa) == []                                          # an agent lists only its own tasks


def test_agent_cannot_touch_a_task_assigned_to_another_agent_even_in_the_same_project(w):
    o = w.o
    qa_task = w.mk(w.a, w.owner_a, "qa_engineer", "QA task")
    designer, qa = o.agent_principal("game_designer"), o.agent_principal("qa_engineer")
    assert o.tasks.get_task(qa_task.id, qa).id == qa_task.id                                # its own task: fine
    o.tasks.add_comment(qa_task.id, "my note", qa)
    for who, task in ((designer, qa_task), (qa, w.ta)):
        for call in (lambda: o.tasks.get_task(task.id, who), lambda: o.tasks.add_comment(task.id, "x", who),
                     lambda: o.tasks.set_result(task.id, "x", who), lambda: o.tasks.update_task(task.id, who, title="x"),
                     lambda: o.tasks.history(task.id, who), lambda: o.tasks.comments(task.id, who)):
            with pytest.raises(DENIED):
                call()
    assert [t.id for t in o.tasks.list_tasks(project_id=w.a.id, principal=designer)] == [w.ta.id]


def test_agents_never_get_operate_capabilities_on_tasks_in_members_only_projects(w):
    o = w.o
    designer = o.agent_principal("game_designer")
    for name in ("assign", "reassign", "transition", "archive_task", "delete_task", "add_dependency", "remove_dependency"):
        with pytest.raises(DENIED):
            mutations(o, w.ta, w.mk(w.a, w.owner_a, "game_designer", "tmp"), designer)[name]()


def test_a_forged_principal_is_refused(w):
    forged = replace(w.owner_a, id="Bea Builder")
    for name, call in {**reads(w.o, w.tb, forged), **mutations(w.o, w.tb, w.ta, forged)}.items():
        with pytest.raises(DENIED):
            call()
    w.unchanged(w.tb)


# ------------------------------------------------------------------ dependencies, history and comments
def test_dependencies_across_projects_are_refused_and_audited(w):
    w.o.access.add_member(w.b.id, w.owner_a.id, "operator", w.owner_b)                      # even a member of BOTH projects
    with pytest.raises(ValidationFailed, match="same project"):
        w.o.tasks.add_dependency(w.ta.id, w.tb.id, w.owner_a)
    with pytest.raises(ValidationFailed, match="same project"):
        w.o.tasks.add_dependency(w.tb.id, w.ta.id, w.owner_a)
    assert w.o.tasks.deps.direct(w.ta.id) == [] and w.o.tasks.deps.direct(w.tb.id) == []
    assert w.o.audit.query(action_prefix="task.access_denied", result="denied")


def test_history_and_comments_do_not_leak_across_projects(w):
    o = w.o
    o.tasks.add_comment(w.tb.id, "private to B", w.owner_b)
    for call in (lambda: o.tasks.comments(w.tb.id, w.owner_a), lambda: o.tasks.history(w.tb.id, w.owner_a),
                 lambda: o.tasks.comments(w.tb.id, w.outsider), lambda: o.tasks.history(w.tb.id, w.outsider)):
        with pytest.raises(DENIED):
            call()
    assert [c.body for c in o.tasks.comments(w.tb.id, w.owner_b)] == ["private to B"]


# ------------------------------------------------------------------ members-only vs non-members
def test_non_member_is_denied_everything_in_a_members_only_project(w):
    for name, call in {**reads(w.o, w.ta, w.outsider), **mutations(w.o, w.ta, w.tb, w.outsider)}.items():
        with pytest.raises(DENIED):
            call()
    w.unchanged(w.ta)
    assert w.o.tasks.list_tasks(principal=w.outsider) == []


def test_string_actors_and_missing_actors_cannot_act_in_members_only_projects(w):
    for who in ("human", "Oscar Operator", "system:workflow", "agent:game_designer", ""):
        with pytest.raises(DENIED):
            w.o.tasks.add_comment(w.ta.id, "x", who)
        with pytest.raises(DENIED):
            w.o.tasks.update_task(w.ta.id, who, title="x")
        with pytest.raises(DENIED):
            w.o.tasks.create_task(w.a.id, "x", acceptance_criteria=["x"], actor=who)
    w.unchanged(w.ta)


def test_system_infrastructure_still_works_with_a_system_principal(w):
    o = w.o
    assert o.tasks.refresh(w.a.id) == []                                                   # default actor is a system principal
    system = o.identity.issue_system("ops")
    assert o.tasks.get_task(w.ta.id, system).id == w.ta.id
    o.tasks.add_comment(w.ta.id, "system note", system)


def test_denials_are_audited_with_the_verified_actor(w):
    before = len(w.o.audit.query(action_prefix="project.access_denied"))
    with pytest.raises(DENIED):
        w.o.tasks.update_task(w.tb.id, w.owner_a, title="x")
    after = w.o.audit.query(action_prefix="project.access_denied")
    assert len(after) == before + 1 and after[0].actor == w.owner_a.id and after[0].project_id == w.b.id
    with pytest.raises(DENIED):
        w.o.tasks.get_task(w.ta.id, w.o.agent_principal("qa_engineer"))
    assert w.o.audit.query(action_prefix="task.access_denied")


# ------------------------------------------------------------------ legacy open projects
def test_legacy_open_projects_keep_global_permission_behaviour_and_still_confine_agents(orch):
    legacy = orch.tasks.create_project("Legacy open")
    assert legacy.access_mode == "open"
    stranger = person(orch, "Sam Stranger")
    t = orch.tasks.create_task(legacy.id, "Open task", acceptance_criteria=["x"], assignee_agent_id="game_designer",
                               actor=stranger)
    assert orch.tasks.get_task(t.id, stranger).id == t.id and orch.tasks.get_task(t.id, None).id == t.id
    orch.tasks.add_comment(t.id, "anyone with the global role", stranger)
    orch.tasks.add_comment(t.id, "legacy string actor still accepted in open projects", "human")   # documented gap
    assert [x.id for x in orch.tasks.list_tasks(project_id=legacy.id, principal=stranger)] == [t.id]
    designer, qa = orch.agent_principal("game_designer"), orch.agent_principal("qa_engineer")
    orch.tasks.add_comment(t.id, "own task", designer)
    with pytest.raises(DENIED):                                                           # agent isolation holds in open mode too
        orch.tasks.add_comment(t.id, "not mine", qa)
    with pytest.raises(DENIED):
        orch.tasks.get_task(t.id, qa)
    orch.access.set_access_mode(legacy.id, "members", orch.people.owner)                    # switching locks out non-members
    with pytest.raises(DENIED):
        orch.tasks.get_task(t.id, stranger)
    with pytest.raises(DENIED):
        orch.tasks.add_comment(t.id, "now blocked", "human")
