import pytest

from studioos.core.exceptions import (PermissionDenied, ProviderDisabled, ProviderError, ValidationFailed,
                                      WorkflowError)
from studioos.core.models import ExecutionStatus as ES, TaskStatus as S
from studioos.providers import DeterministicProvider, ExternalApiProvider, ProviderRequest


@pytest.fixture
def task(orch):
    p = orch.tasks.create_project("X")
    t = orch.tasks.create_task(p.id, "Write loop doc", acceptance_criteria=["documented"],
                               deliverables=["GDD"], assignee_agent_id="game_designer")
    orch.tasks.submit(t.id)
    orch.tasks.refresh(p.id)
    return t


def test_lifecycle_facts_are_separate_and_honest(orch, task):
    ex = orch.executions
    assert ex.lifecycle(task.id) == dict(agent_registered=True, task_scheduled=False, task_executed=False,
                                         ai_execution_completed=False, result_verified=False)
    rec = ex.schedule(task.id, "deterministic", "Vidhya")
    assert rec.status == ES.SCHEDULED and "Write loop doc" in rec.prompt
    assert ex.lifecycle(task.id)["task_scheduled"] and not ex.lifecycle(task.id)["task_executed"]
    done = ex.run(rec.id, "Vidhya")
    assert done.status == ES.EXECUTED and done.ai_executed is False
    assert "no analysis or creative work" in done.output          # scaffold labels itself honestly
    life = ex.lifecycle(task.id)
    assert life["task_executed"] and not life["ai_execution_completed"] and not life["result_verified"]
    ex.verify(rec.id, orch.people.owner, "checked scaffold")
    assert ex.lifecycle(task.id)["result_verified"] and not ex.lifecycle(task.id)["ai_execution_completed"]


def test_claude_assisted_requires_human_attestation(orch, task):
    ex = orch.executions
    rec = ex.schedule(task.id, "claude_assisted", "Vidhya", model="claude-code-interactive")
    waiting = ex.run(rec.id, "Vidhya")
    assert waiting.status == ES.AWAITING_HUMAN and waiting.ai_executed is False
    assert not ex.lifecycle(task.id)["ai_execution_completed"]
    owner = orch.people.owner
    with pytest.raises(ValidationFailed):
        ex.verify(rec.id, owner)                          # nothing executed yet
    for bad in (orch.agent_principal("game_designer"), orch.identity.issue_system("workflow"), "Claude",
                "Vidhya", "agent:game_designer", "", orch.people.viewer):
        with pytest.raises(PermissionDenied):
            ex.attest_ai_result(rec.id, "text", bad)
    assert not ex.get(rec.id).ai_executed
    done = ex.attest_ai_result(rec.id, "Here is the core loop...", owner)
    assert done.status == ES.EXECUTED and done.ai_executed and done.attested_by == "Vidhya"
    assert ex.lifecycle(task.id)["ai_execution_completed"] and not ex.lifecycle(task.id)["result_verified"]
    with pytest.raises(ValidationFailed):
        ex.attest_ai_result(rec.id, "again", owner)       # cannot attest twice
    for bad in ("agent:qa_engineer", "Claude", orch.agent_principal("qa_engineer"), orch.people.viewer):
        with pytest.raises(PermissionDenied):
            ex.verify(rec.id, bad)
    assert not ex.lifecycle(task.id)["result_verified"]


def test_external_api_is_disabled_even_if_configured(orch, task):
    ex = orch.executions
    rec = ex.schedule(task.id, "external_api", "Vidhya")
    out = ex.run(rec.id, "Vidhya")
    assert out.status == ES.FAILED and "disabled" in out.error and not out.ai_executed
    for flags in (dict(), dict(enabled_by_config=True), dict(enabled_by_config=True, has_credentials=True)):
        with pytest.raises(ProviderDisabled):
            ExternalApiProvider(**flags).execute(ProviderRequest(task_id=1, agent_id="a", prompt="p"))
    assert not ExternalApiProvider(True, True).enabled


def test_scheduling_rules(orch, task):
    ex = orch.executions
    with pytest.raises(ProviderError, match="unknown provider"):
        ex.schedule(task.id, "gpt", "Vidhya")
    p = orch.tasks.get_task(task.id).project_id
    bare = orch.tasks.create_task(p, "unassigned", acceptance_criteria=["c"])
    with pytest.raises(ValidationFailed, match="no assigned agent"):
        ex.schedule(bare.id, "deterministic", "Vidhya")
    draft = orch.tasks.create_task(p, "draft", acceptance_criteria=["c"], assignee_agent_id="qa_engineer")
    with pytest.raises(ValidationFailed, match="cannot schedule"):
        ex.schedule(draft.id, "deterministic", "Vidhya")
    rec = ex.schedule(task.id, "deterministic", "Vidhya")
    ex.run(rec.id, "Vidhya")
    with pytest.raises(ValidationFailed, match="not scheduled"):
        ex.run(rec.id, "Vidhya")


def test_deterministic_timeout_failure_and_unknown_handler():
    import time
    prov = DeterministicProvider()
    prov.register_handler("slow", lambda r: time.sleep(1.0) or "late")
    prov.register_handler("boom", lambda r: 1 / 0)
    req = dict(task_id=1, agent_id="a", prompt="p")
    t = prov.execute(ProviderRequest(handler="slow", timeout_seconds=0.1, **req))
    assert t.status == ES.TIMED_OUT and "timed out" in t.error
    f = prov.execute(ProviderRequest(handler="boom", **req))
    assert f.status == ES.FAILED and "ZeroDivisionError" in f.error
    with pytest.raises(ProviderError):
        prov.execute(ProviderRequest(handler="nope", **req))


def test_planning_only_run_blocks_execution(orch):
    p = orch.tasks.create_project("Plan")
    run = orch.workflows.initialize("RPG_GAME_PRODUCTION", p.id, "Vidhya")
    orch.workflows.start(run.id, "Vidhya")
    tid = orch.workflows.task_for_stage(run.id, "research")
    assert orch.tasks.get_task(tid).status == S.ASSIGNED
    rec = orch.executions.schedule(tid, "deterministic", "Vidhya")      # scheduling is planning
    with pytest.raises(WorkflowError, match="planning-only"):
        orch.executions.run(rec.id, "Vidhya")
    orch.workflows.switch_mode(run.id, "manual_execution", "Vidhya")
    assert orch.executions.run(rec.id, "Vidhya").status == ES.EXECUTED
