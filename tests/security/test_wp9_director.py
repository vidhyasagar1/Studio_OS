"""WP9: structured objectives, persisted plans (rule-based / AI-assisted / human-approved), outcome-based branching, bounded rework,
descoping, checkpoints, safe-parallelism analysis. The AI-assisted path is tested with SCRIPTED providers only (no model is run)."""
import json
import sqlite3

import pytest
from pydantic import ValidationError

from studioos.core.exceptions import (AuthenticationError, ConflictError, PermissionDenied, ProviderError, ValidationFailed,
                                      WorkflowError)
from studioos.core.models import ExecutionStatus, ProviderStatus, RunStatus, TaskStatus as S
from studioos.providers.base import AIProvider, ProviderResult
from studioos.studio.director import StructuredObjective
from studioos.workflows.workflow_registry import StageDefinition, WorkflowDefinition

DENIED = (PermissionDenied, AuthenticationError)


class Scripted(AIProvider):
    """A scripted LOCAL provider: returns whatever text the test gives it. Not a model."""
    name = "scripted_local"
    description = "test double"

    def __init__(self, text="", external=False, status=ProviderStatus.AVAILABLE):
        self.text, self.external, self._status, self.calls, self.prompts = text, external, status, 0, []

    def status(self):
        return self._status

    def status_reason(self):
        return "scripted"

    def execute(self, request):
        self.calls += 1
        self.prompts.append(request.prompt)
        return ProviderResult(provider=self.name, status=ExecutionStatus.EXECUTED, text=self.text, ai_executed=True)


@pytest.fixture
def world(orch):
    o = orch
    p = o.projects.create_project("Director game", "", o.people.operator)
    o.access.add_member(p.id, "Alice Approver", "reviewer", o.people.operator)
    o.access.add_member(p.id, o.people.owner.id, "admin", o.people.operator)
    return o, p


def finish(o, task_id):
    for st in (S.IN_PROGRESS, S.REVIEW, S.COMPLETED):
        o.tasks.transition(task_id, st, o.people.operator)


def stage_status(o, run_id):
    return {s["stage"]: s["status"] for s in o.workflows.progress(run_id)["stages"]}


# ------------------------------------------------------------------ structured objectives
def test_objectives_are_validated_and_bounded():
    ok = StructuredObjective(title="Ship a vertical slice", description="x" * 2000, success_criteria=["fun"], priority="high",
                             parameters={"assets_in_scope": False})
    assert ok.priority == "high" and len(ok.as_text()) <= 2000
    for bad in ({"title": "ab"}, {"title": "x" * 121}, {"title": "fine", "description": "x" * 2001},
                {"title": "fine", "success_criteria": ["c"] * 11}, {"title": "fine", "success_criteria": [" "]},
                {"title": "fine", "constraints": ["y" * 301]}, {"title": "fine", "priority": "urgent"},
                {"title": "fine", "workflow_id": "lowercase"}, {"title": "fine", "parameters": {"Bad Name": 1}},
                {"title": "fine", "parameters": {"ok": [1, 2]}}, {"title": "fine", "parameters": {"ok": "x" * 101}},
                {"title": "fine", "deadline": "not a date"}):
        with pytest.raises(ValidationError):
            StructuredObjective(**bad)


# ------------------------------------------------------------------ rule-based plan lifecycle (human approval)
def test_a_plan_is_stored_as_a_draft_and_nothing_exists_until_a_human_approves_and_instantiates_it(world):
    o, p = world
    before = len(o.tasks.for_component("wp9").list_tasks(project_id=p.id))
    plan = o.director.propose_plan(p.id, StructuredObjective(title="Plan the game concept", success_criteria=["a one page concept"],
                                                              parameters={"assets_in_scope": False}), o.people.operator)
    assert plan["status"] == "draft" and plan["planning_mode"] == "rule_based" and plan["created_by"] == "Oscar Operator"
    assert plan["plan"]["parameters"] == {"assets_in_scope": False} and plan["plan"]["workflow_id"]
    assert len(o.tasks.for_component("wp9").list_tasks(project_id=p.id)) == before and o.workflows.list_runs(p.id) == []          # proposing creates nothing
    with pytest.raises(PermissionDenied, match="only an approved plan"):
        o.director.instantiate_plan(plan["id"], o.people.operator)
    with pytest.raises(DENIED):                                                                               # an operator cannot approve
        o.director.decide_plan(plan["id"], True, o.people.operator)
    approved = o.director.decide_plan(plan["id"], True, o.people.approver, "scope is right")
    assert approved["status"] == "approved" and approved["decided_by"] == "Alice Approver"
    run = o.director.instantiate_plan(plan["id"], o.people.operator, mode="planning_only")
    assert run.status == RunStatus.RUNNING and len(o.tasks.for_component("wp9").list_tasks(project_id=p.id)) > before
    final = o.director.get_plan(plan["id"], o.people.operator)
    assert final["status"] == "instantiated" and final["run_id"] == run.id
    with pytest.raises(PermissionDenied):
        o.director.instantiate_plan(plan["id"], o.people.operator)                                           # only once
    with pytest.raises(ConflictError):
        o.director.decide_plan(plan["id"], False, o.people.approver)                                         # decisions are final
    assert [a.action for a in o.audit.query(action_prefix="director.plan_")][:3] == [
        "director.plan_instantiated", "director.plan_approved", "director.plan_proposed"]


def test_a_rejected_plan_can_never_become_a_run_and_plan_rows_are_protected(world):
    o, p = world
    plan = o.director.propose_plan(p.id, "A plan nobody wants here", o.people.operator)
    o.director.decide_plan(plan["id"], False, o.people.owner, "not now")
    with pytest.raises(PermissionDenied, match="rejected"):
        o.director.instantiate_plan(plan["id"], o.people.operator)
    for sql in ("UPDATE director_plans SET plan_json='{}'", "UPDATE director_plans SET planner='x'", "DELETE FROM director_plans",
                "UPDATE director_plans SET status='approved'", "UPDATE director_plans SET decision_note='changed'"):
        with pytest.raises(sqlite3.DatabaseError):
            o.conn.execute(sql)
    d = o.director.propose_plan(p.id, "Another draft plan to test", o.people.operator)
    for sql in (f"UPDATE director_plans SET status='instantiated' WHERE id={d['id']}",
                f"UPDATE director_plans SET status='approved' WHERE id={d['id']}"):                           # no decider / skipping a step
        with pytest.raises(sqlite3.DatabaseError):
            o.conn.execute(sql)
    with pytest.raises(sqlite3.DatabaseError, match="created as a draft"):
        o.conn.execute("INSERT INTO director_plans (project_id,objective_json,plan_json,planner,planning_mode,status,created_by,created_at) "
                       "VALUES (?,?,?,?,?,?,?,?)", (p.id, "{}", "{}", "x", "rule_based", "approved", "x", "t"))


def test_plans_are_project_scoped_and_denied_to_everyone_without_the_right(world):
    o, p = world
    plan = o.director.propose_plan(p.id, "A plan that stays inside the project", o.people.operator)
    outsider_project = o.projects.create_project("Other", "", o.people.owner)
    for who in (o.agent_principal("game_designer"), "Oscar Operator", None, o.people.viewer):
        with pytest.raises(DENIED):
            o.director.propose_plan(p.id, "A plan from the wrong caller", who)
        with pytest.raises(DENIED):
            o.director.get_plan(plan["id"], who)
    with pytest.raises(DENIED):
        o.director.instantiate_plan(plan["id"], o.people.viewer)
    assert [x["id"] for x in o.director.plans(p.id, o.people.operator)] == [plan["id"]]
    assert o.director.plans(outsider_project.id, o.people.owner) == []
    with pytest.raises(DENIED):
        o.director.plans(outsider_project.id, o.people.operator)                                              # not a member there


def test_a_plan_is_refused_after_its_workflow_definition_changed_or_while_blocked(world):
    o, p = world
    plan = o.director.propose_plan(p.id, "A plan about version changes", o.people.operator)
    o.director.decide_plan(plan["id"], True, o.people.approver)
    wf = o.workflow_registry.get(plan["plan"]["workflow_id"])
    bumped = wf.model_copy(update={"version": "9.9.9"})
    o.workflow_registry._defs[wf.id] = bumped if hasattr(o.workflow_registry, "_defs") else bumped
    try:
        with pytest.raises(ValidationFailed, match="changed from"):
            o.director.instantiate_plan(plan["id"], o.people.operator)
    finally:
        o.workflow_registry._defs[wf.id] = wf
    assert o.director.get_plan(plan["id"], o.people.operator)["status"] == "approved"                         # still approved, untouched


# ------------------------------------------------------------------ AI-assisted planning (proposal only, scripted provider)
GOOD = 'Sure! Here is my choice:\n{"workflow_id": "RPG_GAME_PRODUCTION", "parameters": {}, "rationale": "Early design work"}\nThanks.'


def test_an_ai_proposal_is_validated_stored_as_a_draft_and_needs_the_same_human_approval(world):
    o, p = world
    prov = Scripted(GOOD)
    o.providers.register(prov)
    tasks_before = len(o.tasks.for_component("wp9").list_tasks(project_id=p.id))
    plan = o.director.propose_plan(p.id, StructuredObjective(title="Design an RPG concept", success_criteria=["clear"]), o.people.operator,
                                   planner="ai_assisted", provider="scripted_local", model="m1")
    assert plan["planning_mode"] == "ai_assisted" and plan["status"] == "draft"
    assert plan["plan"]["workflow_id"] == "RPG_GAME_PRODUCTION" and "ai-assisted (scripted_local/m1)" in plan["planner"]
    assert any("AI proposal from scripted_local: Early design work" in c for c in plan["plan"]["chosen_because"])
    assert len(o.tasks.for_component("wp9").list_tasks(project_id=p.id)) == tasks_before and prov.calls == 1                       # a proposal creates nothing
    assert "Design an RPG concept" in prov.prompts[0] and "<<<" in prov.prompts[0]                              # objective is quoted as data
    with pytest.raises(PermissionDenied):
        o.director.instantiate_plan(plan["id"], o.people.operator)                                            # not without approval
    o.director.decide_plan(plan["id"], True, o.people.approver, "reviewed the AI proposal")
    assert o.director.instantiate_plan(plan["id"], o.people.operator).status == RunStatus.RUNNING


@pytest.mark.parametrize("answer,match", [
    ("no json here", "no JSON object"),
    ("{not json}", "not valid JSON"),
    ('{"workflow_id": "EVIL_WORKFLOW"}', "unknown workflow"),
    ('{"workflow_id": "GAME_PRODUCTION", "tasks": ["rm -rf"]}', "unexpected fields"),
    ('{"workflow_id": "GAME_PRODUCTION", "parameters": {"drop_tables": true}}', "not one of"),
    ('{"workflow_id": "GAME_PRODUCTION", "parameters": {"assets_in_scope": [1]}}', "not a short scalar|not one of"),
    ('{"workflow_id": "GAME_PRODUCTION", "parameters": "x"}', "must be an object"),
    ('{"workflow_id": "GAME_PRODUCTION", "rationale": "' + "y" * 501 + '"}', "at most 500"),
    ("{" + "a" * 30_000 + "}", "too long"),
    ('["GAME_PRODUCTION"]', "no JSON object|unexpected|not valid"),
])
def test_ai_answers_that_are_not_a_plain_choice_among_registered_workflows_are_refused(world, answer, match):
    o, p = world
    o.providers.register(Scripted(answer))
    with pytest.raises(ValidationFailed, match=match):
        o.director.propose_plan(p.id, "Plan something with AI", o.people.operator, planner="ai_assisted", provider="scripted_local")
    assert o.director.plans(p.id, o.people.operator) == []                                                    # nothing stored


def test_ai_planning_refuses_external_or_unavailable_providers_without_calling_them(world):
    o, p = world
    ext = Scripted(GOOD, external=True)
    o.providers.register(ext)
    with pytest.raises(PermissionDenied, match="run on this machine"):
        o.director.propose_plan(p.id, "Plan using an external provider", o.people.operator, planner="ai_assisted", provider="scripted_local")
    assert ext.calls == 0
    for name in ("anthropic", "openai"):                                                                      # real external clients: never
        with pytest.raises(PermissionDenied):
            o.director.propose_plan(p.id, "Plan using a real external API", o.people.operator, planner="ai_assisted", provider=name)
    off = Scripted(GOOD, status=ProviderStatus.NOT_CONFIGURED)
    o.providers.register(off)
    with pytest.raises(ProviderError, match="NOT_CONFIGURED"):
        o.director.propose_plan(p.id, "Plan using a disabled provider", o.people.operator, planner="ai_assisted", provider="scripted_local")
    with pytest.raises(ProviderError):
        o.director.propose_plan(p.id, "Plan using the default local model", o.people.operator, planner="ai_assisted", provider="local_model")
    with pytest.raises(ValidationFailed):
        o.director.propose_plan(p.id, "Plan without naming a provider", o.people.operator, planner="ai_assisted")
    with pytest.raises(ValidationFailed):
        o.director.propose_plan(p.id, "Plan with an unknown planner", o.people.operator, planner="autonomous")


# ------------------------------------------------------------------ outcome-based branching
@pytest.fixture
def qa_run(world):
    """A GAME_PRODUCTION run (v1.1.0) driven to the point where quality_assurance is completed and release_preparation waits."""
    o, p = world
    run = o.workflows.initialize("GAME_PRODUCTION", p.id, o.people.operator, "manual_execution", {"assets_in_scope": False})
    o.workflows.start(run.id, o.people.operator)
    for stage in ("research_market", "creative_direction", "game_concept", "game_design", "narrative_design", "worldbuilding",
                  "technical_design", "production_planning", "implementation", "quality_assurance"):
        finish(o, o.workflows.task_for_stage(run.id, stage))
    return o, p, run


def test_a_passed_outcome_continues_and_is_recorded_once(qa_run):
    o, p, run = qa_run
    out = o.workflows.record_outcome(run.id, "quality_assurance", "passed", o.people.operator, "all green")
    assert out["action"] == "continue" and stage_status(o, run.id)["release_preparation"] == "assigned"
    with pytest.raises(WorkflowError, match="already recorded"):
        o.workflows.record_outcome(run.id, "quality_assurance", "passed", o.people.operator)
    assert o.workflows.outcomes(run.id)[0]["note"] == "all green" and o.workflows.outcomes(run.id)[0]["recorded_by"] == "Oscar Operator"
    for sql in ("UPDATE workflow_stage_outcomes SET outcome='x'", "DELETE FROM workflow_stage_outcomes"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            o.conn.execute(sql)


def test_needs_rework_redoes_the_path_blocks_later_stages_and_is_bounded(qa_run):
    o, p, run = qa_run
    before = len(o.tasks.for_component("wp9").list_tasks(project_id=p.id))
    out = o.workflows.record_outcome(run.id, "quality_assurance", "needs_rework", o.people.operator, "crash on level 2")
    assert out["loop"] == 1 and out["new_stages"] == ["implementation#1", "quality_assurance#1"]
    assert out["later_stages_now_waiting"] == ["release_preparation"]
    assert len(o.tasks.for_component("wp9").list_tasks(project_id=p.id)) == before + 2
    st = stage_status(o, run.id)
    assert st["implementation#1"] == "assigned" and st["quality_assurance#1"] == "pending" and st["release_preparation"] == "pending"
    impl1 = o.tasks.for_component("wp9").get_task(o.workflows.task_for_stage(run.id, "implementation#1"))
    assert impl1.title.startswith("Rework 1:") and "crash on level 2" in impl1.description and impl1.assignee_agent_id == "unity_programmer"
    release = o.workflows.task_for_stage(run.id, "release_preparation")
    with pytest.raises(Exception):                                                                           # cannot be started yet
        o.tasks.transition(release, S.IN_PROGRESS, o.people.operator)
    finish(o, o.workflows.task_for_stage(run.id, "implementation#1"))
    finish(o, o.workflows.task_for_stage(run.id, "quality_assurance#1"))
    assert stage_status(o, run.id)["release_preparation"] == "assigned"                                      # unblocked by the re-check
    # a second loop is allowed, a third is refused (max_loops 2) and needs a human decision
    out2 = o.workflows.record_outcome(run.id, "quality_assurance#1", "needs_rework", o.people.operator, "still failing")
    assert out2["loop"] == 2 and out2["new_stages"] == ["implementation#2", "quality_assurance#2"]
    finish(o, o.workflows.task_for_stage(run.id, "implementation#2"))
    finish(o, o.workflows.task_for_stage(run.id, "quality_assurance#2"))
    with pytest.raises(WorkflowError, match="rework limit reached"):
        o.workflows.record_outcome(run.id, "quality_assurance#2", "needs_rework", o.people.operator)
    o.workflows.record_outcome(run.id, "quality_assurance#2", "passed", o.people.operator)
    assert o.workflows.progress(run.id)["total"] == 13 - 1 + 4                                                # (asset stage skipped) + 4 clones
    cps = o.workflows.checkpoints(run.id)
    assert len(cps) == 3 and "after outcome 'needs_rework' of quality_assurance" in cps[0]["label"] and cps[0]["status"] == "running"
    assert o.audit.query(action_prefix="workflow.outcome_recorded") and o.audit.verify_integrity()["ok"]


def test_the_run_completes_after_rework_when_everything_is_finished(qa_run):
    o, p, run = qa_run
    o.workflows.record_outcome(run.id, "quality_assurance", "needs_rework", o.people.operator)
    finish(o, o.workflows.task_for_stage(run.id, "implementation#1"))
    finish(o, o.workflows.task_for_stage(run.id, "quality_assurance#1"))
    o.workflows.record_outcome(run.id, "quality_assurance#1", "passed", o.people.operator)
    finish(o, o.workflows.task_for_stage(run.id, "release_preparation"))
    assert o.workflows.progress(run.id)["completed"] == 14 - 1 and o.workflows.get_run(run.id).status == RunStatus.RUNNING


def test_outcomes_are_refused_when_they_do_not_make_sense_or_nobody_may_record_them(qa_run):
    o, p, run = qa_run
    with pytest.raises(ValidationFailed, match="has no outcome 'maybe'"):
        o.workflows.record_outcome(run.id, "quality_assurance", "maybe", o.people.operator)
    with pytest.raises(ValidationFailed, match="has no outcome"):
        o.workflows.record_outcome(run.id, "implementation", "passed", o.people.operator)                    # declares none
    o.workflows.record_outcome(run.id, "quality_assurance", "needs_rework", o.people.operator)
    with pytest.raises(WorkflowError, match="not completed"):
        o.workflows.record_outcome(run.id, "quality_assurance#1", "passed", o.people.operator)               # the re-check is pending
    with pytest.raises(Exception):
        o.workflows.record_outcome(run.id, "no_such_stage", "passed", o.people.operator)
    for who in (o.agent_principal("qa_engineer"), o.people.viewer, "Oscar Operator", None, o.identity.issue_system("workflow")):
        with pytest.raises(DENIED):
            o.workflows.record_outcome(run.id, "quality_assurance", "passed", who)
    assert [x["outcome"] for x in o.workflows.outcomes(run.id)] == ["needs_rework"]                         # only the legitimate one


def test_rework_is_refused_once_a_later_stage_has_started_and_on_a_non_running_run(qa_run):
    o, p, run = qa_run
    o.workflows.record_outcome(run.id, "quality_assurance", "passed", o.people.operator)
    o.tasks.transition(o.workflows.task_for_stage(run.id, "release_preparation"), S.IN_PROGRESS, o.people.operator)
    # the same stage cannot get a second outcome, so use a fresh run for the "later stage started" rule
    run2 = o.workflows.initialize("GAME_PRODUCTION", p.id, o.people.operator, "manual_execution", {"assets_in_scope": False})
    o.workflows.start(run2.id, o.people.operator)
    for stage in ("research_market", "creative_direction", "game_concept", "game_design", "narrative_design", "worldbuilding",
                  "technical_design", "production_planning", "implementation", "quality_assurance"):
        finish(o, o.workflows.task_for_stage(run2.id, stage))
    o.tasks.transition(o.workflows.task_for_stage(run2.id, "release_preparation"), S.IN_PROGRESS, o.people.operator)
    with pytest.raises(WorkflowError, match="already started"):
        o.workflows.record_outcome(run2.id, "quality_assurance", "needs_rework", o.people.operator)
    assert o.workflows.outcomes(run2.id) == [] and o.workflows.progress(run2.id)["total"] == 12                # rolled back, nothing cloned
    o.workflows.pause(run2.id, o.people.operator)
    with pytest.raises(WorkflowError, match="running run"):
        o.workflows.record_outcome(run2.id, "quality_assurance", "passed", o.people.operator)


def test_outcome_branching_needs_the_definition_version_the_run_was_created_from(qa_run):
    o, p, run = qa_run
    wf = o.workflow_registry.get("GAME_PRODUCTION")
    o.workflow_registry._defs["GAME_PRODUCTION"] = wf.model_copy(update={"version": "2.0.0"})
    try:
        with pytest.raises(WorkflowError, match="created from GAME_PRODUCTION v1.1.0"):
            o.workflows.record_outcome(run.id, "quality_assurance", "passed", o.people.operator)
    finally:
        o.workflow_registry._defs["GAME_PRODUCTION"] = wf


def _tiny_workflow(o):
    def stage(sid, agent, deps=(), outcomes=None):
        return StageDefinition(id=sid, name=sid.title(), agent=agent, acceptance_criteria=["done"], deliverables=[f"{sid} doc"],
                               depends_on=list(deps), outcomes=outcomes or {})
    wf = WorkflowDefinition(id="TINY_SKIP", name="Tiny", version="1.0.0", stages=[
        stage("design", "game_designer", outcomes={"descope": {"action": "skip", "targets": ["polish"]},
                                                   "keep": {"action": "continue"}}),
        stage("build", "unity_programmer", ["design"]),
        stage("polish", "qa_engineer", ["build"]),
        stage("promo", "marketing_agent", ["design"])])
    wf.validate_structure()
    o.workflow_registry.register(wf)
    return wf


def test_a_skip_outcome_descopes_later_stages_and_the_run_still_completes(world):
    o, p = world
    _tiny_workflow(o)
    run = o.workflows.initialize("TINY_SKIP", p.id, o.people.operator, "manual_execution")
    o.workflows.start(run.id, o.people.operator)
    finish(o, o.workflows.task_for_stage(run.id, "design"))
    out = o.workflows.record_outcome(run.id, "design", "descope", o.people.operator, "no budget for polish")
    assert out["cancelled_stages"] == ["polish"] and stage_status(o, run.id)["polish"] == "cancelled"
    finish(o, o.workflows.task_for_stage(run.id, "build"))
    finish(o, o.workflows.task_for_stage(run.id, "promo"))
    assert o.workflows.get_run(run.id).status == RunStatus.COMPLETED                                          # cancelled stage does not block


def test_a_skip_is_refused_when_a_target_has_started(world):
    o, p = world
    _tiny_workflow(o)
    run = o.workflows.initialize("TINY_SKIP", p.id, o.people.operator, "manual_execution")
    o.workflows.start(run.id, o.people.operator)
    finish(o, o.workflows.task_for_stage(run.id, "design"))
    finish(o, o.workflows.task_for_stage(run.id, "build"))
    o.tasks.transition(o.workflows.task_for_stage(run.id, "polish"), S.IN_PROGRESS, o.people.operator)
    with pytest.raises(WorkflowError, match="already started or finished"):
        o.workflows.record_outcome(run.id, "design", "descope", o.people.operator)
    assert stage_status(o, run.id)["polish"] == "in_progress" and o.workflows.outcomes(run.id) == []


@pytest.mark.parametrize("owner,outcomes,match", [
    ("design", {"x": {"action": "rework", "target": "build"}}, "rework target"),                           # redo a LATER stage
    ("design", {"x": {"action": "rework"}}, "rework target"),                                              # no target
    ("build", {"x": {"action": "rework", "target": "nowhere"}}, "rework target"),
    ("build", {"x": {"action": "skip", "targets": ["build"]}}, "skip targets must be later"),               # itself
    ("build", {"x": {"action": "skip", "targets": ["design"]}}, "skip targets must be later"),              # an earlier stage
    ("design", {"x": {"action": "skip", "targets": []}}, "skip targets must be later"),
    ("design", {"x": {"action": "skip", "targets": ["nowhere"]}}, "skip targets must be later"),
    ("design", {"x": {"action": "continue", "target": "design"}}, "takes no targets"),
])
def test_workflow_definitions_with_incoherent_outcome_rules_are_rejected(owner, outcomes, match):
    def stage(sid, agent, deps=()):
        return StageDefinition(id=sid, name=sid, agent=agent, acceptance_criteria=["x"], depends_on=list(deps),
                               outcomes=outcomes if sid == owner else {})
    wf = WorkflowDefinition(id="BAD_RULES", name="Bad", version="1.0.0", stages=[stage("design", "game_designer"),
                                                                                  stage("build", "unity_programmer", ["design"])])
    with pytest.raises(ValidationFailed, match=match):
        wf.validate_structure()


def test_outcome_rule_shapes_are_validated_by_the_model():
    for bad in ({"action": "explode"}, {"action": "rework", "target": "a", "max_loops": 0}, {"action": "rework", "target": "a", "max_loops": 6}):
        with pytest.raises(ValidationError):
            StageDefinition(id="s", name="s", agent="a", acceptance_criteria=["x"], outcomes={"ok": bad})
    with pytest.raises(ValidationError):
        StageDefinition(id="s", name="s", agent="a", acceptance_criteria=["x"], outcomes={"bad name!": {"action": "continue"}})


# ------------------------------------------------------------------ safe parallelism and checkpoints
def test_the_parallel_batch_picks_independent_ready_work_for_distinct_agents_and_starts_nothing(world):
    o, p = world
    op = o.people.operator

    def mk(title, agent, deliverable):
        t = o.tasks.create_task(p.id, title, acceptance_criteria=["x"], assignee_agent_id=agent, deliverables=[deliverable], actor=op)
        o.tasks.submit(t.id, op)
        return t
    a, b = mk("Design", "game_designer", "Doc A"), mk("Code", "unity_programmer", "Build"),
    c = mk("Second design", "game_designer", "Doc C")           # same agent as `a`
    d = mk("Duplicate doc", "qa_engineer", "doc a")             # shares a deliverable with `a` (case-insensitive)
    e = mk("Audio", "audio_designer", "Sounds")
    o.tasks.refresh(p.id, op)
    before = {t.id: t.status for t in o.tasks.for_component("wp9").list_tasks(project_id=p.id)}
    res = o.director.parallel_batch(p.id, op, max_batch=3)
    ids = [x["task_id"] for x in res["batch"]]
    assert ids == [a.id, b.id, e.id] and len({x["agent"] for x in res["batch"]}) == 3
    why = {x["task_id"]: x["reason"] for x in res["excluded"]}
    assert "already in this batch" in why[c.id] and "shares a deliverable" in why[d.id]
    assert {t.id: t.status for t in o.tasks.for_component("wp9").list_tasks(project_id=p.id)} == before                           # nothing started
    assert len(o.director.parallel_batch(p.id, op, max_batch=1)["batch"]) == 1
    for bad in (0, 6, True, "3"):
        with pytest.raises(ValidationFailed):
            o.director.parallel_batch(p.id, op, max_batch=bad)
    for who in (o.people.viewer, None, "Oscar Operator"):
        with pytest.raises(DENIED):
            o.director.parallel_batch(p.id, who)


def test_manual_checkpoints_record_progress_and_are_validated(qa_run):
    o, p, run = qa_run
    cp = o.workflows.checkpoint(run.id, o.people.operator, "before the release review")
    assert cp["label"] == "before the release review" and cp["completed"] == 10 and cp["status"] == "running"
    assert any(s["stage"] == "quality_assurance" and s["status"] == "completed" for s in cp["stages"])
    for bad in ("", "  ", "x" * 201):
        with pytest.raises(ValidationFailed):
            o.workflows.checkpoint(run.id, o.people.operator, bad)
    for who in (o.people.viewer, o.agent_principal("qa_engineer"), None):
        with pytest.raises(DENIED):
            o.workflows.checkpoint(run.id, who, "nope")
    assert len(o.workflows.checkpoints(run.id)) == 1


def test_pause_resume_and_cancel_still_work_after_a_rework_loop(qa_run):
    o, p, run = qa_run
    o.workflows.record_outcome(run.id, "quality_assurance", "needs_rework", o.people.operator)
    o.workflows.pause(run.id, o.people.operator)
    assert o.workflows.get_run(run.id).status == RunStatus.PAUSED
    o.workflows.resume(run.id, o.people.operator)
    cancelled = o.workflows.cancel(run.id, o.people.operator, "scope change")
    assert cancelled.status == RunStatus.CANCELLED
    assert all(s in ("completed", "cancelled") for s in stage_status(o, run.id).values())                     # clones were cancelled too
