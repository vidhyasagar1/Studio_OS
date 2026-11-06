import pytest

from studioos.agents.registry import AgentRegistry
from studioos.core.exceptions import (ApprovalRequired, DependencyCycle, InvalidTransition,
                                      NotFoundError, PermissionDenied, ValidationFailed)
from studioos.core.identity import IdentityService
from studioos.core.models import ActionCategory, TaskPriority, TaskStatus as S
from studioos.tasks.task_manager import TaskManager
from studioos.tasks.task_validator import ALLOWED, can_transition, normalize_due_date
from tests.conftest import AGENTS_DIR, make_people

CRIT = ["done when reviewed"]


@pytest.fixture
def tm(conn):
    reg = AgentRegistry(conn, AGENTS_DIR)
    reg.load_directory()
    ident = IdentityService(conn)
    mgr = TaskManager(conn, reg, identity=ident)
    mgr.people = make_people(ident)
    mgr.owner = mgr.people.owner
    return mgr


@pytest.fixture
def proj(tm):
    return tm.create_project("Alpha")


def mk(tm, proj, title="t", **kw):
    kw.setdefault("acceptance_criteria", CRIT)
    return tm.create_task(proj.id, title, **kw)


def run_to_review(tm, t, agent="game_designer"):
    tm.submit(t.id)
    tm.assign(t.id, agent)
    tm.refresh(t.project_id)
    tm.transition(t.id, S.IN_PROGRESS, "human")
    return tm.transition(t.id, S.REVIEW, "human")


def test_crud_and_defaults(tm, proj):
    t = mk(tm, proj, "Design loop", description="d", priority=TaskPriority.HIGH,
           deliverables=["GDD"], due_date="2030-01-31")
    assert t.status == S.DRAFT and t.priority == TaskPriority.HIGH and t.due_date == "2030-01-31"
    assert t.deliverables == ["GDD"] and t.uid
    u = tm.update_task(t.id, title="Design core loop", acceptance_criteria=["a", "b"])
    assert u.title == "Design core loop" and u.acceptance_criteria == ["a", "b"]
    assert [h.to_status for h in tm.history(t.id)] == ["draft"]
    with pytest.raises(NotFoundError):
        tm.get_task(999)
    with pytest.raises(ValidationFailed):
        tm.update_task(t.id, status="completed")        # status only via transition
    with pytest.raises(ValidationFailed):
        tm.update_task(t.id, title="  ")


@pytest.mark.parametrize("kw", [{"title": ""}, {"title": "x" * 201}, {"due_date": "31/01/2030"},
                                {"due_date": "2030-13-45"}, {"assignee_agent_id": "ghost"}])
def test_validation(tm, proj, kw):
    args = {"title": "ok", **kw}
    with pytest.raises(Exception):
        tm.create_task(proj.id, **args)


def test_duplicate_project_and_missing_project(tm, proj):
    with pytest.raises(ValidationFailed):
        tm.create_project("Alpha")
    with pytest.raises(NotFoundError):
        tm.create_task(999, "x")


def test_due_date_normalization():
    assert normalize_due_date("") is None
    assert normalize_due_date("2030-05-01T10:00:00") == "2030-05-01T10:00:00"


def test_submit_requires_acceptance_criteria(tm, proj):
    bare = tm.create_task(proj.id, "bare")
    with pytest.raises(ValidationFailed, match="acceptance"):
        tm.submit(bare.id)
    ok = mk(tm, proj)
    assert tm.submit(ok.id).status == S.PENDING


def test_state_machine_table_is_consistent():
    assert set(ALLOWED) == set(S)
    assert not ALLOWED[S.COMPLETED] and not ALLOWED[S.CANCELLED]
    assert can_transition(S.FAILED, S.PENDING) and not can_transition(S.DRAFT, S.COMPLETED)


def test_full_lifecycle_with_revision(tm, proj):
    t = mk(tm, proj)
    tm.submit(t.id)
    assert tm.refresh(proj.id)[0].id == t.id            # PENDING -> READY (no assignee yet)
    assert tm.get_task(t.id).status == S.READY
    with pytest.raises(ValidationFailed):               # needs assignee
        tm.transition(t.id, S.ASSIGNED, "human")
    assert tm.assign(t.id, "game_designer").status == S.ASSIGNED   # READY + assign -> ASSIGNED
    tm.transition(t.id, S.IN_PROGRESS, "human")
    tm.transition(t.id, S.REVIEW, "human")
    tm.transition(t.id, S.REVISION_REQUIRED, tm.owner, "needs work")
    tm.transition(t.id, S.IN_PROGRESS, "human")
    tm.transition(t.id, S.REVIEW, "human")
    assert tm.transition(t.id, S.COMPLETED, tm.owner).status == S.COMPLETED
    seq = [h.to_status for h in tm.history(t.id)]
    assert seq == ["draft", "pending", "ready", "assigned", "in_progress", "review",
                   "revision_required", "in_progress", "review", "completed"]
    with pytest.raises(InvalidTransition):
        tm.transition(t.id, S.IN_PROGRESS, "human")
    with pytest.raises(ValidationFailed):
        tm.update_task(t.id, title="edit completed")


def test_agents_cannot_complete_their_own_work(tm, proj):
    t = run_to_review(tm, mk(tm, proj))
    with pytest.raises(PermissionDenied):                 # name string: no authority at all
        tm.transition(t.id, S.COMPLETED, "agent:game_designer")
    assert tm.transition(t.id, S.COMPLETED, tm.owner).status == S.COMPLETED


def test_dependencies_gate_progress_and_detect_cycles(tm, proj):
    a, b, c = (mk(tm, proj, x) for x in "abc")
    tm.add_dependency(b.id, a.id)
    tm.add_dependency(c.id, b.id)
    for bad in ((a.id, c.id), (a.id, a.id)):
        with pytest.raises(DependencyCycle):
            tm.add_dependency(*bad)
    assert tm.deps.topological_order(proj.id) == [a.id, b.id, c.id]
    for t in (a, b, c):
        tm.submit(t.id)
    assert [t.id for t in tm.refresh(proj.id)] == [a.id]
    with pytest.raises(InvalidTransition, match="unmet"):
        tm.transition(b.id, S.READY, "human")
    other = tm.create_project("Beta")
    x = mk(tm, other)
    with pytest.raises(ValidationFailed, match="same project"):
        tm.add_dependency(a.id, x.id)
    tm.assign(a.id, "game_designer")
    tm.transition(a.id, S.IN_PROGRESS, "human")
    tm.transition(a.id, S.REVIEW, "human")
    tm.transition(a.id, S.COMPLETED, tm.owner)
    assert [t.id for t in tm.refresh(proj.id)] == [b.id]


def test_failed_dependency_blocks_then_recovers(tm, proj):
    a, b = mk(tm, proj, "a"), mk(tm, proj, "b")
    tm.add_dependency(b.id, a.id)
    tm.submit(a.id)
    tm.submit(b.id)
    tm.assign(a.id, "game_designer")
    tm.refresh(proj.id)
    tm.transition(a.id, S.IN_PROGRESS, "human")
    tm.transition(a.id, S.FAILED, "human")
    tm.refresh(proj.id)
    assert tm.get_task(b.id).status == S.BLOCKED
    tm.transition(a.id, S.PENDING, "human", "retry")
    tm.refresh(proj.id)
    assert tm.get_task(b.id).status == S.PENDING
    assert tm.get_task(a.id).status == S.ASSIGNED          # preset agent -> auto-assigned


def test_manual_block_is_not_auto_unblocked(tm, proj):
    a = mk(tm, proj)
    tm.submit(a.id)
    tm.transition(a.id, S.BLOCKED, "human", "waiting on founder")
    tm.refresh(proj.id)
    assert tm.get_task(a.id).status == S.BLOCKED


def test_assignment_rules(tm, proj):
    from studioos.core.models import AgentStatus
    t = mk(tm, proj)
    tm.registry.deactivate("qa_engineer")
    with pytest.raises(ValidationFailed, match="not active"):
        tm.assign(t.id, "qa_engineer")
    with pytest.raises(NotFoundError):
        tm.assign(t.id, "ghost")
    r = run_to_review(tm, mk(tm, proj, "r"))
    with pytest.raises(ValidationFailed, match="cannot reassign"):
        tm.assign(r.id, "game_designer")
    assert tm.registry.get("qa_engineer").status == AgentStatus.INACTIVE


def test_filter_search_and_overdue(tm, proj):
    a = mk(tm, proj, "Combat balance", description="tune swords", priority=TaskPriority.HIGH,
           due_date="2000-01-01")
    b = mk(tm, proj, "Dialogue pass", assignee_agent_id="narrative_designer")
    assert [t.id for t in tm.search("sword")] == [a.id]
    assert [t.id for t in tm.list_tasks(priority=TaskPriority.HIGH)] == [a.id]
    assert [t.id for t in tm.list_tasks(assignee="narrative_designer")] == [b.id]
    assert [t.id for t in tm.list_tasks(overdue_before="2024-01-01")] == [a.id]
    assert len(tm.list_tasks(project_id=proj.id, status=S.DRAFT)) == 2
    assert tm.list_tasks(text="zzz") == []
    assert [t.id for t in tm.search("%")] == []        # LIKE wildcard in user text is literal-ish


def test_delete_requires_destructive_approval(tm, proj):
    t = mk(tm, proj)
    with pytest.raises(ApprovalRequired):               # no approval manager wired
        tm.delete_task(t.id)
    submitted = mk(tm, proj, "s")
    tm.submit(submitted.id)
    with pytest.raises(ValidationFailed, match="draft"):
        tm.delete_task(submitted.id)
