"""Phase 3: task management extras, workflows (conditions/versions/recovery), safe scheduler, Studio Director."""
import sqlite3

import pytest

from studioos.core.config import Settings
from studioos.core.exceptions import (AuthenticationError, NotFoundError, PermissionDenied, ValidationFailed,
                                      WorkflowError)
from studioos.core.models import ActionCategory as AC, AgentState as A, ExecutionStatus as ES, TaskStatus as S
from studioos.providers import AIProvider, ProviderResult
from studioos.studio.orchestrator import StudioOrchestrator
from studioos.workflows.workflow_registry import StageDefinition, WorkflowDefinition, WorkflowRegistry
from tests.conftest import AGENTS_DIR, PASSPHRASE, make_people

SPEC_STAGES = ["research_market", "creative_direction", "game_concept", "game_design", "narrative_design",
               "worldbuilding", "technical_design", "production_planning", "asset_production", "implementation",
               "quality_assurance", "release_preparation", "publishing_review"]


def mk(o, agent="game_designer", project=None, title="Task", **kw):
    project = project or o.tasks.create_project(f"Proj {len(o.tasks.list_projects())}")
    t = o.tasks.create_task(project.id, title, acceptance_criteria=["done"], assignee_agent_id=agent, **kw)
    o.tasks.submit(t.id)
    o.tasks.refresh(project.id)
    return o.tasks.get_task(t.id)


def file_orch(tmp_path, first=True):
    s = Settings(db_path=tmp_path / "s.db", agents_dir=AGENTS_DIR, log_dir=tmp_path / "l", reports_dir=tmp_path / "r",
                 backup_dir=tmp_path / "b")
    o = StudioOrchestrator.from_settings(s)
    if first:
        o.people = make_people(o.identity)
    else:
        o.people = type("P", (), {"owner": o.identity.authenticate("Vidhya", PASSPHRASE),
                                  "operator": o.identity.authenticate("Oscar Operator", PASSPHRASE)})
    return o


# ================================================================== task management
def test_comments_are_append_only_attributed_and_validated(orch):
    t = mk(orch)
    c1 = orch.tasks.add_comment(t.id, "Looks good", orch.people.operator)
    with pytest.raises(PermissionDenied, match="not assigned"):                      # another agent cannot comment
        orch.tasks.add_comment(t.id, "intruder", orch.agent_principal("qa_engineer"))
    c2 = orch.tasks.add_comment(t.id, "Agent note", orch.agent_principal("game_designer"))
    c3 = orch.tasks.add_comment(t.id, "legacy label", "agent:someone")
    assert [(c.author, c.author_type) for c in (c1, c2, c3)] == [("Oscar Operator", "user"), ("agent:game_designer", "agent"),
                                                                 ("agent:someone", "agent")]
    assert [c.id for c in orch.tasks.comments(t.id)] == [c1.id, c2.id, c3.id]
    for bad in ("", "   ", "x" * 5001):
        with pytest.raises(ValidationFailed):
            orch.tasks.add_comment(t.id, bad, orch.people.operator)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        orch.conn.execute("UPDATE task_comments SET body='edited'")
    assert orch.audit.query(action_prefix="task.commented", project_id=t.project_id)
    with pytest.raises(NotFoundError):
        orch.tasks.comments(9999)


def test_deliverables_are_references_validated_and_attributed(orch):
    t = mk(orch)
    d = orch.tasks.attach_deliverable(t.id, "GDD", "projects/p1/GDD.md", orch.agent_principal("game_designer"))
    assert (d.name, d.ref, d.kind, d.added_by) == ("GDD", "projects/p1/GDD.md", "document", "agent:game_designer")
    orch.tasks.attach_deliverable(t.id, "Build", "execution:7", orch.people.operator, kind="build")
    assert [x.name for x in orch.tasks.deliverables(t.id)] == ["GDD", "Build"]
    for kw in (dict(name="GDD", ref="x"), dict(name="", ref="x"), dict(name="n", ref=" "), dict(name="n" * 201, ref="x"),
               dict(name="n", ref="a\x00b"), dict(name="n", ref="x" * 501), dict(name="n", ref="x", kind="virus")):
        with pytest.raises(ValidationFailed):
            orch.tasks.attach_deliverable(t.id, actor=orch.people.operator, **kw)
    for st in (S.IN_PROGRESS, S.REVIEW):
        orch.tasks.transition(t.id, st, "x")
    orch.tasks.transition(t.id, S.COMPLETED, orch.people.owner)
    with pytest.raises(ValidationFailed, match="can no longer"):
        orch.tasks.attach_deliverable(t.id, "Late", "x", orch.people.operator)


def test_reassign_requires_reason_active_agent_and_leaves_a_trail(orch):
    t = mk(orch, "game_designer")
    with pytest.raises(ValidationFailed, match="reason"):
        orch.tasks.reassign(t.id, "narrative_designer", orch.people.operator, " ")
    orch.agents.deactivate("narrative_designer", "x")
    with pytest.raises(ValidationFailed, match="not active"):
        orch.tasks.reassign(t.id, "narrative_designer", orch.people.operator, "why")
    moved = orch.tasks.reassign(t.id, "qa_engineer", orch.people.operator, "needs testing skills")
    assert moved.assignee_agent_id == "qa_engineer" and moved.status == S.ASSIGNED
    assert "reassigned from game_designer to qa_engineer: needs testing" in orch.tasks.comments(t.id)[-1].body
    assert orch.audit.query(action_prefix="task.reassigned")[0].details["from_agent"] == "game_designer"
    unassigned = orch.tasks.create_task(t.project_id, "free", acceptance_criteria=["c"])
    with pytest.raises(ValidationFailed, match="use assign"):
        orch.tasks.reassign(unassigned.id, "qa_engineer", orch.people.operator, "r")
    orch.tasks.transition(t.id, S.IN_PROGRESS, "x")
    with pytest.raises(ValidationFailed, match="cannot reassign"):
        orch.tasks.reassign(t.id, "game_designer", orch.people.operator, "r")


def test_priority_and_deadline_management(orch):
    from studioos.core.models import TaskPriority as P
    t = mk(orch)
    assert orch.tasks.set_priority(t.id, P.CRITICAL, orch.people.operator).priority == P.CRITICAL
    assert orch.tasks.update_task(t.id, "x", due_date="2031-02-03").due_date == "2031-02-03"
    with pytest.raises(ValidationFailed):
        orch.tasks.update_task(t.id, "x", due_date="soon")


def test_archive_policy(orch):
    t = mk(orch)
    for who in ("Vidhya", orch.agent_principal("qa_engineer"), orch.people.viewer):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            orch.tasks.archive_task(t.id, who, "tidy")
    with pytest.raises(ValidationFailed, match="finished"):
        orch.tasks.archive_task(t.id, orch.people.operator, "tidy")
    for st in (S.IN_PROGRESS, S.REVIEW):
        orch.tasks.transition(t.id, st, "x")
    orch.tasks.transition(t.id, S.COMPLETED, orch.people.operator)
    with pytest.raises(ValidationFailed, match="reason"):
        orch.tasks.archive_task(t.id, orch.people.operator, " ")
    a = orch.tasks.archive_task(t.id, orch.people.operator, "milestone closed")
    assert a.archived_at and orch.audit.query(action_prefix="task.archived")[0].details["reason"] == "milestone closed"
    assert t.id not in [x.id for x in orch.tasks.list_tasks(project_id=t.project_id)]            # hidden by default
    assert t.id in [x.id for x in orch.tasks.list_tasks(project_id=t.project_id, include_archived=True)]
    assert orch.tasks.get_task(t.id).status == S.COMPLETED and orch.tasks.history(t.id)           # nothing was erased
    with pytest.raises(ValidationFailed, match="already archived"):
        orch.tasks.archive_task(t.id, orch.people.operator, "again")
    for fn in (lambda: orch.tasks.update_task(t.id, "x", title="n"), lambda: orch.tasks.add_comment(t.id, "c", "x"),
               lambda: orch.tasks.attach_deliverable(t.id, "n", "r", "x")):
        with pytest.raises(ValidationFailed, match="archived"):
            fn()


def test_readiness_graph_and_waiting_approval(orch):
    p = orch.tasks.create_project("G")
    a = mk(orch, project=p, title="A")
    b = orch.tasks.create_task(p.id, "B", acceptance_criteria=["c"], assignee_agent_id="qa_engineer")
    c = orch.tasks.create_task(p.id, "C", acceptance_criteria=["c"], assignee_agent_id="qa_engineer",
                               approval_category=AC.EXTERNAL_PUBLISH)
    orch.tasks.add_dependency(b.id, a.id)
    orch.tasks.add_dependency(c.id, b.id)
    for t in (b, c):
        orch.tasks.submit(t.id)
    orch.tasks.refresh(p.id)
    assert orch.tasks.readiness(a.id)["ready"] and not orch.tasks.readiness(b.id)["ready"]
    assert orch.tasks.readiness(b.id)["unmet"] == [a.id] and "waiting for dependencies" in orch.tasks.readiness(b.id)["reasons"][0]
    g = orch.tasks.dependency_graph(p.id)
    assert {"from": a.id, "to": b.id} in g["edges"] and {"from": b.id, "to": c.id} in g["edges"]
    assert g["order"] == [a.id, b.id, c.id] and g["ready"] == [a.id] and g["blocked"] == []
    assert {n["id"] for n in g["nodes"]} == {a.id, b.id, c.id}
    for st in (S.IN_PROGRESS, S.REVIEW):
        orch.tasks.transition(a.id, st, "x")
    orch.tasks.transition(a.id, S.COMPLETED, orch.people.owner)
    orch.tasks.refresh(p.id)
    for st in (S.IN_PROGRESS, S.REVIEW):
        orch.tasks.transition(b.id, st, "x")
    orch.tasks.transition(b.id, S.COMPLETED, orch.people.owner)
    orch.tasks.refresh(p.id)
    waiting = orch.tasks.waiting_approval(p.id)
    assert waiting == [{"task_id": c.id, "title": "C", "needs": "external_publish", "pending_approvals": []}]
    ap = orch.approvals.request(AC.EXTERNAL_PUBLISH, "post", "agent:marketing_agent", task_id=c.id)
    assert orch.tasks.waiting_approval(p.id)[0]["pending_approvals"] == [ap.id]


def test_task_history_comments_and_deliverables_persist_across_restart(tmp_path):
    o = file_orch(tmp_path)
    t = mk(o, title="Persistent")
    o.tasks.add_comment(t.id, "remember me", o.people.operator)
    o.tasks.attach_deliverable(t.id, "Doc", "docs/x.md", o.people.operator)
    o.tasks.transition(t.id, S.IN_PROGRESS, "x")
    o.close()
    o2 = file_orch(tmp_path, first=False)
    t2 = o2.tasks.get_task(t.id)
    assert t2.status == S.IN_PROGRESS and [h.to_status for h in o2.tasks.history(t.id)][-2:] == ["assigned", "in_progress"]
    assert o2.tasks.comments(t.id)[0].body == "remember me" and o2.tasks.deliverables(t.id)[0].name == "Doc"
    o2.close()


# ================================================================== workflows
def test_game_production_workflow_matches_the_specified_stages(orch):
    wf = orch.workflow_registry.get("GAME_PRODUCTION")
    assert [s.id for s in wf.stages] == SPEC_STAGES
    order = [s.id for s in wf.topological_stages()]
    for s in wf.stages:
        assert all(order.index(d) < order.index(s.id) for d in s.depends_on)
    assert wf.stage("publishing_review").approval_category == AC.EXTERNAL_PUBLISH
    assert wf.stage("asset_production").run_if == {"param": "assets_in_scope", "equals": True, "default": True}
    assert {s.agent for s in wf.stages} <= {a.id for a in orch.agents.list()}


def test_conditional_stage_is_skipped_and_dependents_are_bridged(orch):
    p = orch.tasks.create_project("Cond")
    run = orch.workflows.initialize("GAME_PRODUCTION", p.id, orch.people.operator, parameters={"assets_in_scope": False})
    assert run.workflow_version == "1.1.0" and orch.workflows.get_run(run.id).parameters == {"assets_in_scope": False}
    stages = {s["stage"]: s for s in orch.workflows.progress(run.id)["stages"]}
    assert "asset_production" not in stages and len(stages) == 12
    impl = orch.workflows.task_for_stage(run.id, "implementation")
    planning = orch.workflows.task_for_stage(run.id, "production_planning")
    assert orch.tasks.deps.direct(impl) == [planning]                       # bridged over the skipped stage
    ev = orch.workflows.events_for(run.id)[0]
    assert ev.details["skipped_stages"] == ["asset_production"] and ev.details["parameters"] == {"assets_in_scope": False}
    full = orch.workflows.initialize("GAME_PRODUCTION", p.id, orch.people.operator)            # default: included
    assert len(orch.workflows.progress(full.id)["stages"]) == 13
    assert orch.tasks.deps.direct(orch.workflows.task_for_stage(full.id, "implementation")) == sorted([
        orch.workflows.task_for_stage(full.id, "production_planning"), orch.workflows.task_for_stage(full.id, "asset_production")])


def test_workflow_parameters_and_project_state_are_validated(orch):
    p = orch.tasks.create_project("V")
    for bad in ({"x": [1]}, {"x": {"a": 1}}, {"x": "y" * 201}, {1: "a"}):
        with pytest.raises(ValidationFailed, match="scalar"):
            orch.workflows.initialize("GAME_PRODUCTION", p.id, orch.people.operator, parameters=bad)
    orch.tasks.set_project_status(p.id, "on_hold", orch.people.operator)
    with pytest.raises(WorkflowError, match="on_hold"):
        orch.workflows.initialize("GAME_PRODUCTION", p.id, orch.people.operator)
    assert orch.tasks.list_tasks(project_id=p.id) == []                                         # nothing half-created


def test_run_if_is_validated_and_evaluated():
    base = dict(id="s", name="s", agent="qa_engineer", acceptance_criteria=["c"])
    for bad in ({}, {"param": ""}, {"param": "a"}, {"param": "a", "equals": 1, "in": [1]}, {"param": "a", "in": 3},
                {"param": "a", "equals": 1, "extra": 2}):
        with pytest.raises(Exception):
            StageDefinition(run_if=bad, **base)
    eq = StageDefinition(run_if={"param": "mode", "equals": "full"}, **base)
    assert eq.applies({"mode": "full"}) and not eq.applies({"mode": "lite"})
    assert not eq.applies({})                                  # missing param -> default True, which is not 'full'
    inn = StageDefinition(run_if={"param": "tier", "in": ["a", "b"], "default": "a"}, **base)
    assert inn.applies({}) and inn.applies({"tier": "b"}) and not inn.applies({"tier": "c"})
    assert StageDefinition(**base).applies({"anything": 1})


def test_definition_versions_are_persisted_once_and_changes_create_a_new_row(orch):
    rows = orch.workflows.register_definitions(orch.identity.issue_system("workflow"))
    assert all(not r["new"] for r in rows)                                                       # bootstrap already stored them
    assert len(orch.workflows.definition_versions("GAME_PRODUCTION")) == 1
    wf = orch.workflow_registry.get("GAME_PRODUCTION")
    changed = wf.model_copy(update={"version": "1.2.0", "description": "revised"})
    orch.workflow_registry.register(changed)
    assert any(r["new"] and r["version"] == "1.2.0" for r in orch.workflows.register_definitions(orch.identity.issue_system("workflow")))
    assert [v["version"] for v in orch.workflows.definition_versions("GAME_PRODUCTION")] == ["1.1.0", "1.2.0"]
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        orch.conn.execute("UPDATE workflow_definitions SET definition='{}'")
    p = orch.tasks.create_project("pinned")
    run = orch.workflows.initialize("GAME_PRODUCTION", p.id, orch.people.operator)
    assert run.workflow_version == "1.2.0"                                                        # runs record the version used


def test_runs_recover_after_a_restart(tmp_path):
    o = file_orch(tmp_path)
    p = o.tasks.create_project("Restart")
    run = o.workflows.initialize("GAME_PRODUCTION", p.id, o.people.operator, mode="manual_execution")
    o.workflows.start(run.id, o.people.operator)
    o.workflows.begin_stage(run.id, "research_market", o.people.operator)
    o.agents.lifecycle.transition("research_agent", A.BUSY, o.identity.issue_system("agent_runtime"), "mid-flight")
    ex = o.executions.schedule(o.workflows.task_for_stage(run.id, "research_market"), "deterministic", "Vidhya")
    o.close()                                                                                     # "crash"
    o2 = file_orch(tmp_path, first=False)                                                         # from_settings runs recovery
    assert o2.workflows.get_run(run.id).status.value == "running"
    assert o2.agents.get_record("research_agent").lifecycle_state == A.READY
    report = o2.recover_after_restart()
    assert report["workflows"]["runs_resynced"] == [run.id]
    assert report["workflows"]["in_progress_needing_attention"] == [
        {"run_id": run.id, "stage": "research_market", "task_id": o2.workflows.task_for_stage(run.id, "research_market")}]
    assert report["runtime"]["unfinished_executions"][0]["execution_id"] == ex.id
    assert "recovered_after_restart" in [e.event for e in o2.workflows.events_for(run.id)]
    t = o2.workflows.task_for_stage(run.id, "research_market")                                   # work continues from stored state
    o2.tasks.transition(t, S.REVIEW, "x")
    o2.tasks.transition(t, S.COMPLETED, o2.people.owner)
    assert o2.tasks.get_task(o2.workflows.task_for_stage(run.id, "creative_direction")).status == S.ASSIGNED
    o2.close()


# ================================================================== scheduler
def manual_run(o, workflow="GAME_PRODUCTION"):
    p = o.tasks.create_project(f"S-{len(o.tasks.list_projects())}")
    run = o.workflows.initialize(workflow, p.id, o.people.operator, mode="manual_execution")
    o.workflows.start(run.id, o.people.operator)
    return p, run


def test_plan_records_every_decision_with_reasons_in_deterministic_order(orch):
    from studioos.core.models import TaskPriority as P
    p = orch.tasks.create_project("Plan")
    low = mk(orch, project=p, title="low", priority=P.LOW)
    crit = mk(orch, project=p, title="crit", priority=P.CRITICAL)
    blocked = orch.tasks.create_task(p.id, "needs low", acceptance_criteria=["c"], assignee_agent_id="qa_engineer")
    orch.tasks.add_dependency(blocked.id, low.id)
    orch.tasks.submit(blocked.id)
    orch.tasks.refresh(p.id)
    plan = orch.scheduler.plan(p.id)
    assert [x["task_id"] for x in plan if x["eligible"]] == [crit.id, low.id]
    assert orch.scheduler.plan(p.id) == plan                                                      # deterministic
    assert blocked.id not in [x["task_id"] for x in plan]       # a PENDING task is not even a scheduling candidate
    assert orch.scheduler.evaluate_task(orch.tasks.get_task(blocked.id))[0] is False
    rows = orch.scheduler.decisions(task_id=crit.id)
    assert rows[0].decision == "eligible" and rows[0].actor == "system:scheduler" and rows[0].project_id == p.id
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        orch.conn.execute("DELETE FROM scheduler_decisions")


def test_run_executes_sequentially_never_twice_and_never_beyond_the_limit(orch):
    p = orch.tasks.create_project("Seq")
    ts = [mk(orch, agent, project=p, title=f"t{i}") for i, agent in enumerate(
        ["game_designer", "qa_engineer", "art_director", "audio_designer", "asset_creator", "unity_programmer", "release_manager"])]
    out = orch.scheduler.run(p.id, orch.people.operator, limit=2)
    assert [r["task_id"] for r in out["results"]] == [ts[0].id, ts[1].id]
    for r in out["results"]:
        assert r["status"] == "executed" and r["output_valid"] is True
        assert orch.tasks.get_task(r["task_id"]).status == S.REVIEW                               # awaits a HUMAN
    again = orch.scheduler.run(p.id, orch.people.operator, limit=2)
    assert [r["task_id"] for r in again["results"]] == [ts[2].id, ts[3].id]                       # no duplicates
    assert all(len(orch.executions.list_for_task(t.id)) == (1 if t.id in (ts[0].id, ts[1].id, ts[2].id, ts[3].id) else 0)
               for t in ts)
    big = orch.scheduler.run(p.id, orch.people.operator, limit=99)                                # bounded
    assert len(big["results"]) == 3 and len(orch.scheduler.run(p.id, orch.people.operator, limit=5)["results"]) == 0
    assert all(orch.agents.get_record(a).lifecycle_state == A.READY for a in ("game_designer", "qa_engineer"))


def test_a_claude_assisted_run_waits_for_a_human_and_is_not_duplicated(orch):
    t = mk(orch, "qa_engineer")
    out = orch.scheduler.run(t.project_id, orch.people.operator, provider="claude_assisted")
    assert out["results"][0]["status"] == "awaiting_human"
    assert orch.tasks.get_task(t.id).status == S.IN_PROGRESS                                      # not auto-advanced
    assert orch.scheduler.run(t.project_id, orch.people.operator, provider="claude_assisted")["results"] == []
    assert "already pending" in orch.scheduler.decisions(task_id=t.id)[0].reason


def test_revision_makes_a_task_eligible_again_exactly_once(orch):
    t = mk(orch, "qa_engineer")
    orch.scheduler.run(t.project_id, orch.people.operator)
    assert orch.tasks.get_task(t.id).status == S.REVIEW and orch.scheduler.plan(t.project_id) == []   # waiting for a human
    assert orch.scheduler._already_executed(t.id) is not None                                    # and never silently re-run
    orch.tasks.transition(t.id, S.REVISION_REQUIRED, orch.people.operator, "redo")
    assert orch.scheduler.plan(t.project_id)[0]["eligible"]
    orch.scheduler.run(t.project_id, orch.people.operator)
    assert len(orch.executions.list_for_task(t.id)) == 2
    assert orch.scheduler.run(t.project_id, orch.people.operator)["results"] == []


def test_dependencies_workflow_state_and_agent_state_are_respected(orch):
    p, run = manual_run(orch)
    plan = {x["task_id"]: x for x in orch.scheduler.plan(p.id)}
    research = orch.workflows.task_for_stage(run.id, "research_market")
    assert [t for t, x in plan.items() if x["eligible"]] == [research]                           # only the entry stage
    orch.workflows.pause(run.id, orch.people.operator)
    assert "paused" in orch.scheduler.plan(p.id)[0]["reason"]
    orch.workflows.resume(run.id, orch.people.operator)
    orch.agents.pause("research_agent", "x")
    assert "research_agent" in orch.scheduler.plan(p.id)[0]["reason"] and orch.scheduler.run(p.id, orch.people.operator)["results"] == []
    orch.agents.activate("research_agent", orch.people.operator)
    pp, planning_run = (lambda pr: (pr, orch.workflows.initialize("GAME_PRODUCTION", pr.id, orch.people.operator)))(
        orch.tasks.create_project("planning only"))
    orch.workflows.start(planning_run.id, orch.people.operator)
    assert all(not x["eligible"] and "planning_only" in x["reason"] for x in orch.scheduler.plan(pp.id))
    assert orch.scheduler.run(pp.id, orch.people.operator)["results"] == []
    done = orch.scheduler.run(p.id, orch.people.operator)["results"][0]                          # research runs...
    assert done["status"] == "executed"
    orch.tasks.transition(research, S.COMPLETED, orch.people.operator)                           # ...a human completes it...
    nxt = orch.scheduler.plan(p.id)
    assert [x["title"] for x in nxt if x["eligible"]] == ["Creative direction"]                  # ...and only then the next


def test_gated_tasks_run_only_with_a_valid_approval_requested_for_them(orch):
    p = orch.tasks.create_project("Gated")
    t = mk(orch, "marketing_agent", project=p, approval_category=AC.EXTERNAL_PUBLISH)
    assert "requires an approved 'external_publish'" in orch.scheduler.plan(p.id)[0]["reason"]
    assert orch.scheduler.run(p.id, orch.people.operator)["results"] == []
    foreign = orch.approvals.request(AC.EXTERNAL_PUBLISH, "for someone else", "agent:x")              # not linked to the task
    orch.approvals.decide(foreign.id, True, orch.people.owner)
    assert not orch.scheduler.plan(p.id)[0]["eligible"]
    ap = orch.approvals.request(AC.EXTERNAL_PUBLISH, "for this task", "agent:marketing_agent", task_id=t.id)
    assert not orch.scheduler.plan(p.id)[0]["eligible"]                                            # still pending
    orch.approvals.decide(ap.id, True, orch.people.approver)
    orch.approvals.revoke(ap.id, orch.people.owner, "changed mind")
    assert not orch.scheduler.plan(p.id)[0]["eligible"]                                            # revoked
    ap2 = orch.approvals.request(AC.EXTERNAL_PUBLISH, "again", "agent:marketing_agent", task_id=t.id)
    orch.approvals.decide(ap2.id, True, orch.people.approver)
    assert orch.scheduler.plan(p.id)[0]["eligible"] and orch.scheduler.plan(p.id)[0]["approval_id"] == ap2.id
    out = orch.scheduler.run(p.id, orch.people.operator)["results"][0]
    assert out["status"] == "executed" and orch.tasks.get_task(t.id).gate_approval_id == ap2.id
    assert orch.approvals.get(ap2.id).consumed and not orch.approvals.get(foreign.id).consumed


def test_only_humans_or_the_system_can_trigger_the_scheduler_and_projects_stay_separate(orch):
    a, b = mk(orch, "qa_engineer", title="in A"), mk(orch, "game_designer", title="in B")
    for who in (orch.agent_principal("qa_engineer"), "Vidhya", orch.people.viewer, None):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            orch.scheduler.run(a.project_id, who)
    orch.scheduler.run(a.project_id, orch.people.operator, limit=5)
    assert orch.tasks.get_task(a.id).status == S.REVIEW and orch.tasks.get_task(b.id).status == S.ASSIGNED
    assert orch.executions.list_for_task(b.id) == []                                              # the other project is untouched
    assert orch.scheduler.decisions(project_id=b.project_id) == []
    with pytest.raises(PermissionDenied, match="bounded_local"):           # unattended runs need the explicit mode
        orch.scheduler.run(b.project_id, orch.identity.issue_system("ops"))
    orch.projects.set_execution_mode(b.project_id, "bounded_local", orch.people.owner)
    sysrun = orch.scheduler.run(b.project_id, orch.identity.issue_system("ops"))
    assert sysrun["results"][0]["task_id"] == b.id


def test_scheduler_failures_are_recorded_and_unexpected_crashes_leave_a_trace(orch):
    class Crash(AIProvider):
        name = "crash2"

        def execute(self, request):
            raise RuntimeError("provider bug")

    orch.providers.register(Crash())
    t = mk(orch, "qa_engineer")
    with pytest.raises(RuntimeError):
        orch.scheduler.run(t.project_id, orch.people.operator, provider="crash2")
    d = orch.scheduler.decisions(task_id=t.id)[0]
    assert d.decision == "failed" and "provider bug" in d.reason
    assert orch.agents.get_record("qa_engineer").lifecycle_state == A.ERROR
    out = orch.scheduler.run(t.project_id, orch.people.operator)                                  # agent is in ERROR -> not eligible
    assert out["results"] == [] and "already pending" in orch.scheduler.plan(t.project_id)[0]["reason"]   # crash left a dangling execution
    assert orch.runtime.recover_after_restart()["unfinished_executions"][0]["task_id"] == t.id               # ...which recovery surfaces


# ================================================================== studio director
def test_workflow_recommendation_is_rule_based_and_deterministic(orch):
    d = orch.director
    assert d.recommend_workflow("Prepare the Steam release and publish")[0] == "GAME_PRODUCTION"
    assert d.recommend_workflow("Write a concept and design plan for a quest RPG")[0] == "RPG_GAME_PRODUCTION"
    wf, why = d.recommend_workflow("do something unclear")
    assert wf == "GAME_PRODUCTION" and "defaulting" in why[0]
    assert d.recommend_workflow("Steam release") == d.recommend_workflow("Steam release")


def test_plan_objective_produces_a_structured_reviewable_plan(orch):
    p = orch.tasks.create_project("Plan me")
    plan = orch.director.plan_objective(p.id, "Ship a cozy RPG to Steam")
    assert plan.workflow_id == "GAME_PRODUCTION" and plan.planner == "rule-based (no AI model)"
    assert {t.stage_id for t in plan.tasks} == set(SPEC_STAGES) and len(plan.tasks) == 13
    flat = [s for layer in plan.layers for s in layer]
    assert sorted(flat) == sorted(SPEC_STAGES) and plan.layers[0] == ["research_market"]
    by = {t.stage_id: t for t in plan.tasks}
    for t in plan.tasks:
        assert all(flat.index(d) < flat.index(t.stage_id) for d in t.depends_on) and t.agent_ready
    assert plan.approvals_required == ["stage 'publishing_review' needs an approved external_publish"]
    assert any("No approved budget" in r for r in plan.recommendations) and plan.blockers == []
    assert plan.layers[:4] == [["research_market"], ["creative_direction"], ["game_concept"], ["game_design"]]
    assert set(plan.layers[4]) == {"narrative_design", "worldbuilding", "technical_design"}     # independent stages share a layer
    skipped = orch.director.plan_objective(p.id, "x", workflow_id="GAME_PRODUCTION", parameters={"assets_in_scope": False})
    assert [t.stage_id for t in skipped.tasks if t.skipped] == ["asset_production"] and "asset_production" not in sum(skipped.layers, [])
    assert {t.stage_id: t.depends_on for t in skipped.tasks}["implementation"] == ["production_planning"]
    orch.agents.pause("qa_engineer", "x")
    assert orch.director.plan_objective(p.id, "x").blockers == ["stage 'quality_assurance': agent 'qa_engineer' is not ready"]
    orch.budget.set_approved_budget(p.id, 100, orch.people.approver)
    assert not any("No approved budget" in r for r in orch.director.plan_objective(p.id, "x").recommendations)
    for bad in ("", "   ", "x" * 2001):
        with pytest.raises(ValidationFailed):
            orch.director.plan_objective(p.id, bad)
    with pytest.raises(NotFoundError):
        orch.director.plan_objective(p.id, "x", workflow_id="NOPE")
    assert orch.tasks.list_tasks(project_id=p.id) == []                                            # planning creates nothing


def test_instantiate_needs_a_human_and_prepares_pending_approvals_only(orch):
    p = orch.tasks.create_project("Go")
    plan = orch.director.plan_objective(p.id, "Ship to Steam")
    for who in ("Vidhya", orch.agent_principal("ceo_studio_director"), orch.people.viewer, orch.identity.issue_system("x1")):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            orch.director.instantiate(plan, who)
    run = orch.director.instantiate(plan, orch.people.operator)
    assert run.mode == "planning_only" and run.status.value == "running" and len(orch.workflows.progress(run.id)["stages"]) == 13
    assert orch.audit.query(action_prefix="director.plan_instantiated")[0].actor == "Oscar Operator"
    ids = orch.director.prepare_approval_requests(run.id)
    assert len(ids) == 1 and orch.director.prepare_approval_requests(run.id) == []                  # deduplicated
    ap = orch.approvals.get(ids[0])
    assert ap.status.value == "pending" and ap.category == AC.EXTERNAL_PUBLISH and ap.requested_by == "system:studio_director"
    assert ap.task_id == orch.workflows.task_for_stage(run.id, "publishing_review")
    # The Director has no way to approve GOVERNANCE approvals. The only decision method is `decide_plan` (WP9): it decides a stored plan,
    # needs a verified human with approve_requests plus project review rights, and is refused for agents and system principals.
    assert [m for m in dir(orch.director) if m.startswith(("approve", "decide", "verify", "consume"))] == ["decide_plan"]
    plan_row = orch.director.propose_plan(plan.project_id, "A plan to try the decision on", orch.people.operator)
    for who in (orch.identity.issue_system("studio_director"), orch.agent_principal("technical_director")):
        with pytest.raises(PermissionDenied):
            orch.director.decide_plan(plan_row["id"], True, who)
    with pytest.raises(PermissionDenied):
        orch.approvals.decide(ap.id, True, orch.identity.issue_system("studio_director"))           # it cannot approve itself


def test_monitor_reports_blockers_escalations_and_recommendations_from_facts(orch):
    p = orch.tasks.create_project("Watch")
    assert any("No workflow run" in r for r in orch.director.monitor(p.id)["recommendations"])
    run = orch.director.instantiate(orch.director.plan_objective(p.id, "Ship"), orch.people.operator, mode="manual_execution")
    orch.workflows.begin_stage(run.id, "research_market", orch.people.operator)
    t = orch.workflows.task_for_stage(run.id, "research_market")
    orch.tasks.transition(t, S.REVIEW, "x")
    orch.agents.pause("creative_director", "x")
    orch.director.prepare_approval_requests(run.id)
    m = orch.director.monitor(p.id)
    kinds = {(e["type"]) for e in m["escalations"]}
    assert {"review", "approval"} <= kinds
    assert any(b.get("agent_id") == "creative_director" for b in m["blockers"])
    assert m["runs"][0]["status"] == "running" and m["tasks_by_status"]["review"] == 1
    assert any("decision(s) are waiting for a human" in r for r in m["recommendations"])
    assert "Resolve blockers" in " ".join(m["recommendations"])


def test_an_unfinished_execution_can_be_abandoned_by_a_human_so_the_task_can_run_again(orch):
    class Crash(AIProvider):
        name = "crash3"

        def execute(self, request):
            raise RuntimeError("provider bug")

    orch.providers.register(Crash())
    t = mk(orch, "qa_engineer")
    with pytest.raises(RuntimeError):
        orch.scheduler.run(t.project_id, orch.people.operator, provider="crash3")
    dangling = orch.executions.list_for_task(t.id)[0]
    assert dangling.status == ES.SCHEDULED
    assert "already pending" in orch.scheduler.plan(t.project_id)[0]["reason"]
    for who in ("Vidhya", orch.agent_principal("game_designer"), orch.people.viewer, None):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            orch.executions.abandon(dangling.id, who, "crashed")
    with pytest.raises(ValidationFailed, match="reason"):
        orch.executions.abandon(dangling.id, orch.people.operator, " ")
    done = orch.executions.abandon(dangling.id, orch.people.operator, "provider crashed")
    assert done.status == ES.FAILED and "abandoned by Oscar Operator: provider crashed" in done.error and done.finished_at
    assert orch.audit.query(action_prefix="execution.abandoned")[0].details["reason"] == "provider crashed"
    with pytest.raises(ValidationFailed, match="only unfinished"):
        orch.executions.abandon(dangling.id, orch.people.operator, "again")
    orch.agents.activate("qa_engineer", orch.people.operator)                      # the crash had parked the agent
    assert orch.scheduler.plan(t.project_id)[0]["eligible"]
    assert orch.scheduler.run(t.project_id, orch.people.operator)["results"][0]["status"] == "executed"
