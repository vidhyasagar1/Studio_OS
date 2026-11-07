"""QA: concurrent operations on one orchestrator must keep data consistent (single-use approvals, state machine, unique ids)."""
import threading

import pytest

from studioos.core.exceptions import StudioOSError
from studioos.core.models import ActionCategory, TaskStatus as S


def run_parallel(fns):
    barrier = threading.Barrier(len(fns))
    results = [None] * len(fns)

    def wrap(i, fn):
        barrier.wait()
        try:
            results[i] = ("ok", fn())
        except StudioOSError as e:
            results[i] = ("refused", type(e).__name__)
        except Exception as e:                      # anything else is a bug: surface it
            results[i] = ("CRASH", repr(e))
    threads = [threading.Thread(target=wrap, args=(i, f)) for i, f in enumerate(fns)]
    [t.start() for t in threads]
    [t.join(timeout=60) for t in threads]
    return results


def test_a_single_use_approval_is_consumed_exactly_once_under_concurrency(orch):
    ap = orch.approvals.request(ActionCategory.DESTRUCTIVE_OP, "race", orch.people.operator)
    orch.approvals.decide(ap.id, True, orch.people.approver, "ok")
    res = run_parallel([lambda: orch.approvals.consume(ap.id, ActionCategory.DESTRUCTIVE_OP) for _ in range(8)])
    assert [r[0] for r in res].count("CRASH") == 0, res
    assert [r[0] for r in res].count("ok") == 1, res
    assert orch.approvals.list()[0].consumed


def test_the_same_task_can_be_submitted_only_once_concurrently(orch):
    p = orch.projects.create_project("Race", "d", orch.people.operator)
    t = orch.tasks.create_task(p.id, "race task", acceptance_criteria=["c"], actor=orch.people.operator)
    res = run_parallel([lambda: orch.tasks.submit(t.id, orch.people.operator) for _ in range(6)])
    assert [r[0] for r in res].count("CRASH") == 0, res
    assert [r[0] for r in res].count("ok") == 1, res
    assert orch.tasks.get_task(t.id, orch.people.operator).status == S.PENDING
    pending = [h for h in orch.tasks.history(t.id, orch.people.operator) if h.to_status == "pending"]
    assert len(pending) == 1                                                       # one history row, not one per thread


def test_parallel_task_creation_loses_nothing_and_ids_are_unique(orch):
    p = orch.projects.create_project("Bulk", "d", orch.people.operator)
    n = 20
    res = run_parallel([lambda i=i: orch.tasks.create_task(p.id, f"t{i}", acceptance_criteria=["c"], actor=orch.people.operator).id
                        for i in range(n)])
    assert all(r[0] == "ok" for r in res), res
    ids = [r[1] for r in res]
    assert len(set(ids)) == n
    assert len(orch.tasks.list_tasks(project_id=p.id, principal=orch.people.operator)) == n


def test_parallel_project_creation_with_the_same_name_creates_one(orch):
    res = run_parallel([lambda: orch.tasks.create_project("Same Name") for _ in range(5)])
    assert [r[0] for r in res].count("CRASH") == 0, res
    assert [r[0] for r in res].count("ok") == 1, res
    assert len([x for x in orch.tasks.list_projects() if x.name == "Same Name"]) == 1
