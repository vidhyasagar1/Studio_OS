"""Regression: the Task Management page must let an operator create a task and submit it (draft -> pending)."""
import pytest

pytest.importorskip("streamlit")
from tests.integration.test_dashboard import make  # noqa: E402

SEED = 'o.projects.create_project("Flow", "demo", o.people.operator)'


def _button(at, key):
    return next((b for b in at.button if b.key == key), None)


def test_create_then_submit_task_through_the_page(tmp_path):
    at = make(tmp_path, "tasks", actor="operator", seed=SEED).run()
    assert not at.exception, at.exception
    at.text_input(key="nt_title").set_value("Flow task")
    at.text_area(key="nt_crit").set_value("works")
    next(b for b in at.button if b.label == "Create task").click()
    at.run()
    assert not at.exception, at.exception
    assert not at.error, [e.value for e in at.error]
    sel = at.selectbox(key="tk_sel")
    assert any("[draft]" in str(o) and "Flow task" in str(o) for o in sel.options), sel.options
    sub = _button(at, "tk_submit")
    assert sub is not None and not sub.proto.disabled, "Submit must be enabled for a draft task"
    sub.click()
    at.run()
    assert not at.exception, at.exception
    assert not at.error, [e.value for e in at.error]
    assert "[pending]" in at.selectbox(key="tk_sel").options[0] or any("[pending]" in o for o in at.selectbox(key="tk_sel").options)
