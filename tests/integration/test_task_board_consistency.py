"""The Task page: list, board and metric tiles are built from ONE filtered task list; signed-out and revoked-session visitors get nothing."""
import pytest

pytest.importorskip("streamlit")
from tests.integration.test_dashboard import make  # noqa: E402

SEED = '''
from studioos.core.models import TaskPriority, TaskStatus as S
op = o.people.operator
p = o.projects.create_project("Consistency", "d", op)
mk = lambda t, pr=TaskPriority.NORMAL: o.tasks.create_task(p.id, t, "d", pr, ["c"], [], None, None, None, op)
a = mk("Alpha draft"); b = mk("Bravo pending", TaskPriority.HIGH); c = mk("Charlie cancelled"); d = mk("Delta pending")
o.tasks.submit(b.id, op); o.tasks.submit(d.id, op)
o.tasks.submit(c.id, op); o.tasks.transition(c.id, S.CANCELLED, op, "descoped")
'''


def metrics(at):
    return {m.label: int(m.value) for m in at.metric}


def board_titles(at):
    return sorted(m.value.split("** ", 1)[1].replace("\\", "") for m in at.markdown if m.value.startswith("**#"))


def test_metric_tiles_add_up_and_match_the_board_and_the_list(tmp_path):
    at = make(tmp_path, "tasks", actor="operator", seed=SEED).run()
    assert not at.exception
    mv = metrics(at)
    assert mv["Tasks shown"] == 4 and mv["Tasks shown"] == sum(mv[g] for g in ("Draft", "Queued", "Active", "Done", "Needs attention"))
    assert (mv["Draft"], mv["Queued"], mv["Done"]) == (1, 2, 1)
    for r in at.radio:
        if r.key == "tk_view":
            r.set_value("Board")
    at.run()
    assert not at.exception
    assert board_titles(at) == ["Alpha draft", "Bravo pending", "Charlie cancelled", "Delta pending"]


@pytest.mark.parametrize("status,expected", [("pending", ["Bravo pending", "Delta pending"]), ("draft", ["Alpha draft"]),
                                              ("cancelled", ["Charlie cancelled"]), ("completed", [])])
def test_filters_apply_to_board_and_metrics_alike(tmp_path, status, expected):
    at = make(tmp_path, "tasks", actor="operator", seed=SEED).run()
    for s in at.selectbox:
        if s.key == "tk_status":
            s.set_value(status)
    for r in at.radio:
        if r.key == "tk_view":
            r.set_value("Board")
    at.run()
    assert not at.exception
    assert board_titles(at) == sorted(expected)
    assert metrics(at)["Tasks shown"] == len(expected)


def test_signed_out_visitor_sees_an_empty_board_and_zero_metrics(tmp_path):
    at = make(tmp_path, "tasks", actor="", seed=SEED).run()
    for r in at.radio:
        if r.key == "tk_view":
            r.set_value("Board")
    at.run()
    assert not at.exception and board_titles(at) == []
    assert set(metrics(at).values()) == {0}


def test_a_revoked_session_behaves_like_signed_out(tmp_path):
    seed = SEED + "\no.identity.revoke_session(o.people.operator)\n"                  # the dashboard still holds the old principal
    at = make(tmp_path, "tasks", actor="operator", seed=seed).run()
    for r in at.radio:
        if r.key == "tk_view":
            r.set_value("Board")
    at.run()
    assert not at.exception and board_titles(at) == []
    assert any("Sign in" in w.value for w in list(at.warning) + list(at.info))


def test_board_has_a_column_for_every_status_and_an_empty_state(tmp_path):
    at = make(tmp_path, "tasks", actor="operator", seed=SEED).run()
    for r in at.radio:
        if r.key == "tk_view":
            r.set_value("Board")
    at.run()
    headers = [m.value for m in at.markdown if m.value.startswith("**") and not m.value.startswith("**#")]
    for status in ("Draft", "Pending", "Blocked", "Ready", "Assigned", "In Progress", "Review", "Revision Required", "Completed",
                   "Failed", "Cancelled"):
        assert any(h.startswith(f"**{status}**") for h in headers), f"no board column for {status}"
    assert any("No tasks in this column" in c.value for c in at.caption)
