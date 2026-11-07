import pytest
import yaml

from studioos.agents.registry import AgentRegistry
from studioos.core.exceptions import NotFoundError, ValidationFailed, WorkflowError
from studioos.core.models import RunStatus, TaskStatus as S
from studioos.studio.event_manager import EventManager
from studioos.tasks.task_manager import TaskManager
from studioos.workflows.workflow_engine import WorkflowEngine
from studioos.workflows.workflow_registry import WorkflowDefinition, WorkflowRegistry
from studioos.core.identity import IdentityService
from tests.conftest import AGENTS_DIR, make_people

WF = "RPG_GAME_PRODUCTION"
STAGES = ["research", "game_concept", "creative_direction", "game_design", "narrative_design",
          "worldbuilding", "technical_design", "unity_planning", "art_planning", "audio_planning",
          "qa_planning", "marketing_preparation", "release_preparation"]


@pytest.fixture
def env(conn):
    agents = AgentRegistry(conn, AGENTS_DIR)
    agents.load_directory()
    events = EventManager()
    ident = IdentityService(conn)
    tasks = TaskManager(conn, agents, events=events, identity=ident)
    tasks.owner = make_people(ident).owner
    wfr = WorkflowRegistry(agent_registry=agents)
    wfr.load_directory()
    eng = WorkflowEngine(conn, tasks, wfr, events=events)
    events.subscribe("task.status_changed", eng.on_task_changed)
    proj = tasks.create_project("RPG")
    return eng, tasks, wfr, proj, agents


def finish(tasks, task_id):
    tasks.transition(task_id, S.IN_PROGRESS, "human")
    tasks.transition(task_id, S.REVIEW, "human")
    tasks.transition(task_id, S.COMPLETED, tasks.owner)


def test_builtin_definition_has_all_13_stages(env):
    _, _, wfr, _, _ = env
    wf = wfr.get(WF)
    assert [s.id for s in wf.stages] == STAGES
    order = [s.id for s in wf.topological_stages()]
    assert order.index("research") < order.index("game_concept") < order.index("release_preparation")


def test_initialize_generates_tasks_deps_and_stays_planning_only(env):
    eng, tasks, _, proj, _ = env
    run = eng.initialize(WF, proj.id, "human")
    assert run.mode == "planning_only" and run.status == RunStatus.INITIALIZED
    ts = tasks.list_tasks(project_id=proj.id)
    assert len(ts) == 13 and all(t.status == S.PENDING for t in ts)
    assert all(t.assignee_agent_id and t.acceptance_criteria and t.deliverables for t in ts)
    release = next(t for t in ts if t.title == "Release preparation")
    assert len(tasks.deps.direct(release.id)) == 3
    assert [e.event for e in eng.events_for(run.id)] == ["initialized"]


def test_start_promotes_only_entry_stage(env):
    eng, tasks, _, proj, _ = env
    run = eng.initialize(WF, proj.id, "human")
    eng.start(run.id, "human")
    status = {s["stage"]: s["status"] for s in eng.progress(run.id)["stages"]}
    assert status["research"] == "assigned"           # agent preset -> auto-assigned
    assert sum(1 for v in status.values() if v == "pending") == 12


def test_planning_only_refuses_to_start_stages_until_switched(env):
    eng, tasks, _, proj, _ = env
    run = eng.initialize(WF, proj.id, "human")
    eng.start(run.id, "human")
    with pytest.raises(WorkflowError, match="planning-only"):
        eng.begin_stage(run.id, "research", "human")
    eng.switch_mode(run.id, "manual_execution", "human")
    eng.begin_stage(run.id, "research", "human")
    assert tasks.get_task(eng.task_for_stage(run.id, "research")).status == S.IN_PROGRESS
    with pytest.raises(ValidationFailed):
        eng.switch_mode(run.id, "autopilot", "human")


def test_full_run_to_completion_via_events(env):
    eng, tasks, _, proj, _ = env
    run = eng.initialize(WF, proj.id, "human", mode="manual_execution")
    eng.start(run.id, "human")
    guard = 0
    while eng.get_run(run.id).status == RunStatus.RUNNING and guard < 30:
        guard += 1
        ready = [t for t in tasks.list_tasks(project_id=proj.id, status=S.ASSIGNED)]
        assert ready, "workflow stalled"
        finish(tasks, ready[0].id)                    # task events auto-promote the next stages
    prog = eng.progress(run.id)
    assert prog["status"] == "completed" and prog["percent"] == 100 and prog["completed"] == 13


def test_failure_retry_exhaustion_and_recovery(env):
    eng, tasks, _, proj, _ = env
    run = eng.initialize(WF, proj.id, "human", mode="manual_execution")
    eng.start(run.id, "human")
    eng.begin_stage(run.id, "research", "human")
    eng.fail_stage(run.id, "research", "human", "no sources")
    assert tasks.get_task(eng.task_for_stage(run.id, "game_concept")).status == S.BLOCKED
    assert eng.recover(run.id, "human") == {"retried": ["research"], "exhausted": []}
    assert tasks.get_task(eng.task_for_stage(run.id, "game_concept")).status == S.PENDING
    for attempt in range(2):
        eng.begin_stage(run.id, "research", "human")
        eng.fail_stage(run.id, "research", "human")
        if attempt == 0:
            eng.retry_stage(run.id, "research", "human")
    with pytest.raises(WorkflowError, match="exhausted"):
        eng.retry_stage(run.id, "research", "human")
    assert eng.recover(run.id, "human")["exhausted"] == ["research"]
    assert eng.get_run(run.id).status == RunStatus.FAILED
    names = [e.event for e in eng.events_for(run.id)]
    assert "stage_failed" in names and "stage_retried" in names and "recovery" in names


def test_pause_resume_and_cancel(env):
    eng, tasks, _, proj, _ = env
    run = eng.initialize(WF, proj.id, "human", mode="manual_execution")
    with pytest.raises(WorkflowError):
        eng.pause(run.id, "human")                    # not running yet
    eng.start(run.id, "human")
    eng.pause(run.id, "human")
    with pytest.raises(WorkflowError, match="not running"):
        eng.begin_stage(run.id, "research", "human")
    assert eng.resume(run.id, "human").status == RunStatus.RUNNING
    eng.begin_stage(run.id, "research", "human")
    cancelled = eng.cancel(run.id, "human", "scope change")
    assert cancelled.status == RunStatus.CANCELLED
    assert all(t.status == S.CANCELLED for t in tasks.list_tasks(project_id=proj.id))
    with pytest.raises(WorkflowError):
        eng.cancel(run.id, "human")
    with pytest.raises(WorkflowError):
        eng.resume(run.id, "human")


def test_inactive_agent_blocks_initialization_without_side_effects(env):
    eng, tasks, _, proj, agents = env
    agents.deactivate("audio_designer")
    with pytest.raises(ValidationFailed, match="not active"):
        eng.initialize(WF, proj.id, "human")
    assert tasks.list_tasks(project_id=proj.id) == [] and eng.list_runs() == []


def test_definition_validation(tmp_path):
    base = dict(id="X_FLOW", name="x", version="1.0.0")
    stage = dict(name="s", agent="research_agent", acceptance_criteria=["c"])
    cyc = WorkflowDefinition(**base, stages=[
        dict(id="a", depends_on=["b"], **stage), dict(id="b", depends_on=["a"], **stage)])
    with pytest.raises(ValidationFailed, match="cycle"):
        cyc.validate_structure()
    unknown = WorkflowDefinition(**base, stages=[dict(id="a", depends_on=["zzz"], **stage)])
    with pytest.raises(ValidationFailed, match="unknown"):
        unknown.validate_structure()
    dup = WorkflowDefinition(**base, stages=[dict(id="a", **stage), dict(id="a", **stage)])
    with pytest.raises(ValidationFailed, match="duplicate"):
        dup.validate_structure()
    with pytest.raises(Exception):
        WorkflowDefinition(**base, stages=[dict(id="a", name="s", agent="x", acceptance_criteria=[])])
    bad = tmp_path / "bad.yaml"
    bad.write_text("id: [", encoding="utf-8")
    with pytest.raises(ValidationFailed):
        WorkflowRegistry().parse_file(bad)
    with pytest.raises(NotFoundError):
        WorkflowRegistry().get("NOPE")


def test_registry_rejects_unknown_agent(conn):
    agents = AgentRegistry(conn, AGENTS_DIR)
    agents.load_directory()
    wf = WorkflowDefinition(id="Y_FLOW", name="y", version="1.0.0", stages=[
        dict(id="a", name="s", agent="ghost_agent", acceptance_criteria=["c"])])
    with pytest.raises(NotFoundError):
        WorkflowRegistry(agent_registry=agents).register(wf)
