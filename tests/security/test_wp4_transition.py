"""WP4: legacy project transition - recommendations, impact inventory, failure audit, preservation and isolation afterwards."""
import pytest

from studioos.core.exceptions import AuthenticationError, PermissionDenied, ValidationFailed
from studioos.core.models import MemoryScope, TaskStatus as S

DENIED = (PermissionDenied, AuthenticationError)


@pytest.fixture
def legacy(orch):
    o = orch
    proj = o.tasks.create_project("Legacy world")                                  # open: the legacy mode
    op = o.people.operator
    t1 = o.tasks.create_task(proj.id, "Existing design", acceptance_criteria=["x"], assignee_agent_id="game_designer", actor=op)
    o.tasks.submit(t1.id, op)
    o.tasks.refresh(proj.id, op)
    t2 = o.tasks.create_task(proj.id, "Existing QA", acceptance_criteria=["x"], assignee_agent_id="qa_engineer", actor=op)
    o.memory.create(MemoryScope.PROJECT, "game_design", "pillar", "Legacy pillar", principal=op, project_id=proj.id, title="Pillar")
    run = o.workflows.initialize("GAME_PRODUCTION", proj.id, op, "manual_execution")
    return o, proj, t1, t2, run


def counts(o, pid):
    c = o.conn
    return {"tasks": c.execute("SELECT COUNT(*) FROM tasks WHERE project_id=?", (pid,)).fetchone()[0],
            "memory": c.execute("SELECT COUNT(*) FROM memory_entries WHERE project_id=?", (pid,)).fetchone()[0],
            "runs": c.execute("SELECT COUNT(*) FROM workflow_runs WHERE project_id=?", (pid,)).fetchone()[0],
            "assignees": sorted(r[0] for r in c.execute("SELECT assignee_agent_id FROM tasks WHERE project_id=? "
                                                        "AND assignee_agent_id IS NOT NULL", (pid,)))}


def test_the_report_inventories_what_will_be_preserved_and_who_loses_access(legacy):
    o, p, t1, t2, run = legacy
    rep = o.access.transition_report(p.id)
    inv = rep["inventory"]
    assert inv["tasks"] >= 2 and inv["open_tasks"] >= 2 and inv["memory_entries"] == 1 and inv["workflow_runs"] == 1
    assert inv["tasks_by_agent"]["game_designer"] >= 1 and inv["tasks_by_agent"]["qa_engineer"] >= 1   # plus the workflow's own tasks
    assert sorted(rep["agents_with_open_tasks"]) == sorted(set(inv["tasks_by_agent"]) - {"(unassigned)"})
    assert "Oscar Operator" in rep["would_lose_access"] and rep["mode"] == "open" and rep["members"] == {}
    assert o.access.access_mode(p.id) == "open"                                       # a report changes nothing


def test_recommendations_follow_the_global_role_and_recorded_activity(legacy):
    o, p, *_ = legacy
    by = {r["operator"]: r for r in o.access.recommend_members(p.id)}
    assert by["Oscar Operator"]["activity_events"] > 0 and by["Oscar Operator"]["recommended_role"] == "operator"
    assert by["Alice Approver"]["recommended_role"] == "reviewer" and by["Vera Viewer"]["recommended_role"] == "viewer"
    assert by["Vidhya"]["recommended_role"] == "admin" and "separate" in by["Vidhya"]["reason"]
    o.identity.create_operator("Quiet Person", "operator", "correct horse battery", o.people.owner)
    quiet = {r["operator"]: r for r in o.access.recommend_members(p.id)}["Quiet Person"]
    assert quiet["activity_events"] == 0 and quiet["recommended_role"] == "viewer" and "no recorded activity" in quiet["reason"]
    assert [r["activity_events"] for r in o.access.recommend_members(p.id)] == sorted(
        (r["activity_events"] for r in o.access.recommend_members(p.id)), reverse=True)      # busiest first
    assert o.access.access_mode(p.id) == "open" and o.access.members(p.id) == []             # advice only: nothing applied


def test_applying_the_recommendations_preserves_all_project_data_and_agent_assignments(legacy):
    o, p, t1, t2, run = legacy
    before = counts(o, p.id)
    audit_before = o.conn.execute("SELECT COUNT(*) FROM audit_log WHERE project_id=?", (p.id,)).fetchone()[0]
    plan = {r["operator"]: r["recommended_role"] for r in o.access.recommend_members(p.id)
            if r["operator"] in ("Oscar Operator", "Alice Approver")}
    out = o.access.transition_to_members(p.id, o.people.owner, plan, confirm=True)
    assert out["applied"] and o.access.access_mode(p.id) == "members"
    assert counts(o, p.id) == before                                                            # tasks, memory, runs, assignees unchanged
    assert o.conn.execute("SELECT COUNT(*) FROM audit_log WHERE project_id=?", (p.id,)).fetchone()[0] > audit_before   # history only grows
    assert o.workflows.get_run(run.id).project_id == p.id
    assert {m.operator: m.role for m in o.access.members(p.id)} == {"Oscar Operator": "operator", "Alice Approver": "reviewer",
                                                                    "Vidhya": "owner"}


def test_agents_keep_working_on_their_assigned_tasks_after_the_transition_but_only_on_those(legacy):
    o, p, t1, t2, run = legacy
    o.access.transition_to_members(p.id, o.people.owner, {"Oscar Operator": "operator"}, confirm=True)
    designer, qa = o.agent_principal("game_designer"), o.agent_principal("qa_engineer")
    o.tasks.add_comment(t1.id, "designer note", designer)                                      # its own task: still fine
    o.tasks.add_comment(t2.id, "qa note", qa)
    for who, task in ((designer, t2), (qa, t1)):
        with pytest.raises(DENIED):
            o.tasks.add_comment(task.id, "not mine", who)
    assert o.tasks.get_task(t1.id, o.people.operator).id == t1.id


def test_data_is_isolated_after_the_transition(legacy):
    o, p, t1, t2, run = legacy
    o.access.transition_to_members(p.id, o.people.owner, {"Oscar Operator": "operator", "Vera Viewer": "viewer"}, confirm=True)
    outsider, approver = None, o.people.approver                                                 # approver was not kept
    for call in (lambda: o.tasks.get_task(t1.id, outsider), lambda: o.tasks.get_task(t1.id, approver),
                 lambda: o.memory.retrieve(project_id=p.id, principal=approver), lambda: o.memory.retrieve(project_id=p.id),
                 lambda: o.workflows.start(run.id, approver), lambda: o.reports.project_report(p.id, principal=approver),
                 lambda: o.scheduler.preview(p.id, principal=approver)):
        with pytest.raises(DENIED):
            call()
    assert o.memory.retrieve(project_id=p.id, principal=o.people.viewer)                           # kept viewers still read
    with pytest.raises(DENIED):
        o.tasks.add_comment(t1.id, "viewers do not write", o.people.viewer)


def test_an_unauthorized_transition_changes_nothing_and_is_refused_for_every_non_owner(legacy):
    o, p, *_ = legacy
    before = counts(o, p.id)
    for who in (o.people.operator, o.people.approver, o.people.viewer, o.agent_principal("game_designer"), "Vidhya", None):
        with pytest.raises(DENIED):
            o.access.transition_to_members(p.id, who, confirm=True)
    assert o.access.access_mode(p.id) == "open" and counts(o, p.id) == before and o.access.members(p.id) == []


def test_a_failed_transition_rolls_back_and_the_failure_is_recorded(legacy, monkeypatch):
    o, p, *_ = legacy

    def boom(*args, **kwargs):
        raise ValidationFailed("simulated failure while switching the mode")
    monkeypatch.setattr(o.access, "set_access_mode", boom)
    with pytest.raises(ValidationFailed, match="simulated"):
        o.access.transition_to_members(p.id, o.people.owner, {"Oscar Operator": "operator"}, confirm=True)
    monkeypatch.undo()
    assert o.access.access_mode(p.id) == "open" and o.access.members(p.id) == []                       # atomic
    fail = o.audit.query(action_prefix="project.transition_failed")[0]
    assert fail.result == "failure" and fail.project_id == p.id and fail.actor == o.people.owner.id
    assert fail.details["planned_members"] == ["Oscar Operator"] and "simulated" in fail.details["reason"]
    assert o.access.transition_to_members(p.id, o.people.owner, {"Oscar Operator": "operator"}, confirm=True)["applied"]   # and retry works


def test_open_projects_are_never_converted_automatically(orch):
    o = orch
    ids = [o.tasks.create_project(f"Legacy {i}").id for i in range(3)]
    assert all(o.access.access_mode(i) == "open" for i in ids)
    o.access.transition_to_members(ids[0], o.people.owner, confirm=True)
    assert [o.access.access_mode(i) for i in ids] == ["members", "open", "open"]                       # only the chosen one
    assert {r["project_id"] for r in o.access.open_projects()} == set(ids[1:])
