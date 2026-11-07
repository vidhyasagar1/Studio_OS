"""QA: workflow run lifecycle, retries and outcomes must be safe under concurrent callers."""
import pytest

from studioos.core.models import RunStatus
from tests.integration.test_concurrency_qa import run_parallel

WF = "GAME_PRODUCTION"


@pytest.fixture
def wf(orch):
    o = orch
    op, appr = o.people.operator, o.people.approver
    proj = o.projects.create_project("WfRace", "d", op)
    o.access.add_member(proj.id, "Alice Approver", "admin", op)

    def new_run(mode="planning_only"):
        return o.workflows.initialize(WF, proj.id, op, mode)
    return o, proj, new_run


def count(res, kind):
    return [r[0] for r in res].count(kind)


def events(o, run_id, kind):
    return [e for e in o.workflows.events_for(run_id) if e.event == kind]


def test_concurrent_start_applies_once(wf):
    o, proj, new_run = wf
    run = new_run()
    res = run_parallel([lambda: o.workflows.start(run.id, o.people.operator) for _ in range(6)])
    assert count(res, "CRASH") == 0, res
    assert count(res, "ok") == 1, res
    assert len(events(o, run.id, "started")) == 1
    assert o.workflows.get_run(run.id).status == RunStatus.RUNNING


def test_concurrent_cancel_applies_once(wf):
    o, proj, new_run = wf
    run = new_run()
    o.workflows.start(run.id, o.people.operator)
    res = run_parallel([lambda: o.workflows.cancel(run.id, o.people.operator, "race") for _ in range(6)])
    assert count(res, "CRASH") == 0, res
    assert count(res, "ok") == 1, res
    assert len(events(o, run.id, "cancelled")) == 1
    assert o.workflows.get_run(run.id).status == RunStatus.CANCELLED


def test_concurrent_pause_and_resume_leave_a_consistent_state(wf):
    o, proj, new_run = wf
    run = new_run()
    o.workflows.start(run.id, o.people.operator)
    op = o.people.operator
    res = run_parallel([lambda: o.workflows.pause(run.id, op) for _ in range(4)] + [lambda: o.workflows.resume(run.id, op) for _ in range(4)])
    assert count(res, "CRASH") == 0, res
    pauses, resumes = len(events(o, run.id, "paused")), len(events(o, run.id, "resumed"))
    final = o.workflows.get_run(run.id).status
    # every recorded event must correspond to a real transition: running -pause-> paused -resume-> running ...
    expected = RunStatus.PAUSED if pauses == resumes + 1 else RunStatus.RUNNING
    assert pauses - resumes in (0, 1) and final == expected, (pauses, resumes, final)


def test_cancel_racing_start_never_leaves_a_started_cancelled_mess(wf):
    o, proj, new_run = wf
    run = new_run()
    op = o.people.operator
    res = run_parallel([lambda: o.workflows.start(run.id, op), lambda: o.workflows.cancel(run.id, op, "race")])
    assert count(res, "CRASH") == 0, res
    final = o.workflows.get_run(run.id).status
    assert final in (RunStatus.RUNNING, RunStatus.CANCELLED)
    assert len(events(o, run.id, "started")) <= 1 and len(events(o, run.id, "cancelled")) <= 1


def test_concurrent_retries_never_exceed_max_retries(wf):
    o, proj, new_run = wf
    run = o.workflows.initialize(WF, proj.id, o.people.operator, "planning_only")
    stage = o.workflows.progress(run.id)["stages"][0]
    o.conn.execute("UPDATE tasks SET status='failed' WHERE id=?", (stage["task_id"],))        # setup only: simulate a failed stage
    o.conn.commit()
    res = run_parallel([lambda: o.workflows.retry_stage(run.id, stage["stage"], o.people.operator) for _ in range(8)])
    assert count(res, "CRASH") == 0, res
    row = o.conn.execute("SELECT attempts, max_retries FROM workflow_run_stages WHERE run_id=? AND stage_id=?",
                         (run.id, stage["stage"])).fetchone()
    assert row[0] <= row[1], f"attempts {row[0]} exceed max_retries {row[1]}"
    assert row[0] == len(events(o, run.id, "stage_retried")), "attempt counter and retry events disagree"


def test_an_outcome_is_recorded_once_under_concurrency(wf):
    o, proj, new_run = wf
    run = new_run()
    o.workflows.start(run.id, o.people.operator)
    qa = next(s for s in o.workflows.progress(run.id)["stages"] if s["stage"] == "quality_assurance")
    o.conn.execute("UPDATE tasks SET status='completed' WHERE id=?", (qa["task_id"],))        # setup only: the stage finished
    o.conn.commit()
    res = run_parallel([lambda: o.workflows.record_outcome(run.id, "quality_assurance", "passed", o.people.approver, "ok")
                        for _ in range(6)])
    assert count(res, "CRASH") == 0, res
    assert count(res, "ok") == 1, res
    assert o.conn.execute("SELECT count(*) FROM workflow_stage_outcomes WHERE run_id=?", (run.id,)).fetchone()[0] == 1
    assert len(events(o, run.id, "outcome_recorded")) == 1
