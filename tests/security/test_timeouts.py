"""Execution timeouts: what is enforced, and what is honestly reported when it is not."""
import threading
import time

import pytest

from studioos.core.exceptions import ProviderError
from studioos.core.models import ExecutionStatus as ES
from studioos.providers import DeterministicProvider, ProviderRequest

REQ = dict(task_id=1, agent_id="game_designer", prompt="p")


# ------------------------------------------------------------- thread handlers: cannot be killed
def test_thread_timeout_reports_that_the_handler_may_still_be_running():
    finished = threading.Event()

    def slow(req):
        time.sleep(0.6)
        finished.set()
        return "late"

    prov = DeterministicProvider()
    prov.register_handler("slow", slow)
    res = prov.execute(ProviderRequest(handler="slow", timeout_seconds=0.1, **REQ))
    assert res.status == ES.TIMED_OUT and res.ai_executed is False and res.text == ""
    assert "cannot be forcibly stopped" in res.error and "may still be running" in res.error
    assert res.usage["isolation"] == "thread" and res.usage["may_still_be_running"] is True
    # The limitation is real, and the test proves it: the "timed out" handler keeps running to completion.
    assert finished.wait(3), "expected the thread handler to keep running after the timeout"


def test_thread_handler_success_and_failure_paths():
    prov = DeterministicProvider()
    prov.register_handler("boom", lambda r: 1 / 0)
    ok = prov.execute(ProviderRequest(**REQ))                                   # default scaffold handler
    assert ok.status == ES.EXECUTED and "no analysis or creative work" in ok.text
    assert ok.usage["isolation"] == "thread" and "may_still_be_running" not in ok.usage
    bad = prov.execute(ProviderRequest(handler="boom", **REQ))
    assert bad.status == ES.FAILED and "ZeroDivisionError" in bad.error
    with pytest.raises(ProviderError):
        prov.execute(ProviderRequest(handler="missing", **REQ))


def test_timed_out_result_is_never_reported_as_executed(orch):
    """The adapter records TIMED_OUT, task_executed stays False, and nothing claims the handler stopped."""
    class Slow(DeterministicProvider):
        name = "slowtest"

        def execute(self, request):
            self.register_handler("slow", lambda r: time.sleep(0.5) or "late")
            return super().execute(request.model_copy(update={"handler": "slow", "timeout_seconds": 0.1}))

    orch.providers.register(Slow())
    p = orch.tasks.create_project("T")
    t = orch.tasks.create_task(p.id, "Slow job", acceptance_criteria=["c"], assignee_agent_id="game_designer")
    orch.tasks.submit(t.id)
    orch.tasks.refresh(p.id)
    rec = orch.executions.run(orch.executions.schedule(t.id, "slowtest", "Vidhya").id, "Vidhya")
    assert rec.status == ES.TIMED_OUT and rec.finished_at is not None and not rec.ai_executed
    assert rec.usage["may_still_be_running"] is True and "may still be running" in rec.error
    life = orch.executions.lifecycle(t.id)
    assert life["task_scheduled"] and not life["task_executed"] and not life["result_verified"]
    with pytest.raises(Exception):                               # a timed-out run cannot be verified
        orch.executions.verify(rec.id, orch.people.owner)


# --------------------------------------------------- process handlers: enforceable termination
def test_isolated_handler_runs_and_returns(tmp_path):
    prov = DeterministicProvider()
    prov.register_isolated_handler("quick", "tests.helpers_handlers:quick")
    res = prov.execute(ProviderRequest(handler="quick", timeout_seconds=60, **REQ))
    assert res.status == ES.EXECUTED and res.text == "done:1"
    assert res.usage["isolation"] == "process" and res.usage["pid"] and "may_still_be_running" not in res.usage


def test_isolated_handler_failures_are_reported():
    prov = DeterministicProvider()
    prov.register_isolated_handler("explode", "tests.helpers_handlers:explode")
    prov.register_isolated_handler("nomod", "tests.no_such_module:fn")
    prov.register_isolated_handler("nofn", "tests.helpers_handlers:no_such_function")
    for name, needle in (("explode", "handler blew up"), ("nomod", "ModuleNotFoundError"),
                         ("nofn", "AttributeError")):
        res = prov.execute(ProviderRequest(handler=name, timeout_seconds=60, **REQ))
        assert res.status == ES.FAILED and needle in res.error and res.text == ""


@pytest.mark.parametrize("ref", ["", "no_colon", "mod:", ":fn", "a b:c", "mod:fn; import os", "../x:y",
                                 "os:system", "mod.fn"])
def test_isolated_handler_refs_are_validated(ref):
    if ref == "os:system":
        DeterministicProvider().register_isolated_handler("ok", ref)      # shape is valid; it is only ever
        return                                                            # called with a ProviderRequest argument
    with pytest.raises(ProviderError):
        DeterministicProvider().register_isolated_handler("x", ref)


def test_isolated_timeout_really_terminates_the_process(tmp_path):
    marker = tmp_path / "marker.txt"
    prov = DeterministicProvider()
    prov.register_isolated_handler("sleeper", "tests.helpers_handlers:sleep_then_mark")
    start = time.monotonic()
    res = prov.execute(ProviderRequest(handler="sleeper", timeout_seconds=2.0,
                                       metadata={"sleep": 6, "marker": str(marker)}, **REQ))
    elapsed = time.monotonic() - start
    assert res.status == ES.TIMED_OUT and res.text == ""
    assert res.usage["terminated"] is True and res.usage["may_still_be_running"] is False
    assert "terminated and confirmed stopped" in res.error
    assert elapsed < 6, f"should return soon after the 2s timeout, took {elapsed:.1f}s"
    time.sleep(5)                                    # well past when the handler would have finished (6s from start)
    assert not marker.exists(), "handler kept running after being 'terminated'"


def test_isolated_handler_that_finishes_in_time_does_complete(tmp_path):
    marker = tmp_path / "ok.txt"
    prov = DeterministicProvider()
    prov.register_isolated_handler("sleeper", "tests.helpers_handlers:sleep_then_mark")
    res = prov.execute(ProviderRequest(handler="sleeper", timeout_seconds=60,
                                       metadata={"sleep": 0.1, "marker": str(marker)}, **REQ))
    assert res.status == ES.EXECUTED and marker.read_text().startswith("finished by pid")
    assert str(res.usage["pid"]) in marker.read_text()                    # and it really ran in the child process
