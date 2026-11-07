"""QA pass: task edge cases found by probing the real TaskManager (invalid enums, dependency misuse, cancellation, edits)."""
import pytest

from studioos.core.exceptions import (DependencyCycle, InvalidTransition, NotFoundError, StudioOSError,
                                      ValidationFailed)
from studioos.core.models import TaskPriority, TaskStatus as S
from tests.unit.test_tasks import mk, proj, tm  # noqa: F401  (fixtures + helper)


@pytest.mark.parametrize("bad", ["urgent!!", "", "NORMAL ", "1", None])
def test_invalid_priority_is_a_validation_error_not_a_crash(tm, proj, bad):
    with pytest.raises(ValidationFailed):
        tm.create_task(proj.id, "x", priority=bad, acceptance_criteria=["c"])
    assert tm.list_tasks(project_id=proj.id, principal=tm.owner) == []             # nothing was written


def test_invalid_priority_and_status_on_existing_tasks_are_validation_errors(tm, proj):
    t = mk(tm, proj)
    with pytest.raises(ValidationFailed):
        tm.set_priority(t.id, "nope", tm.owner)
    with pytest.raises(ValidationFailed):
        tm.transition(t.id, "nope", tm.owner)
    assert tm.get_task(t.id, tm.owner).status == S.DRAFT


def test_every_error_the_dashboard_can_hit_is_a_studioos_error(tm, proj):
    """run_action only catches StudioOSError; anything else would crash the page."""
    t = mk(tm, proj)
    calls = [lambda: tm.add_dependency(t.id, t.id, tm.owner), lambda: tm.add_dependency(t.id, 9999, tm.owner),
             lambda: tm.create_task(proj.id, "", acceptance_criteria=[]), lambda: tm.create_task(999, "x"),
             lambda: tm.create_task(proj.id, "x", due_date="31-12-2026"), lambda: tm.assign(t.id, "nobody", tm.owner),
             lambda: tm.transition(t.id, S.COMPLETED, tm.owner)]
    for call in calls:
        with pytest.raises(StudioOSError):
            call()


def test_dependency_misuse(tm, proj):
    a, b = mk(tm, proj, "a"), mk(tm, proj, "b")
    with pytest.raises(DependencyCycle):
        tm.add_dependency(a.id, a.id, tm.owner)                                    # self
    with pytest.raises(NotFoundError):
        tm.add_dependency(a.id, 9999, tm.owner)                                    # missing
    tm.add_dependency(a.id, b.id, tm.owner)
    tm.add_dependency(a.id, b.id, tm.owner)                                        # duplicate is idempotent
    assert tm.deps.direct(a.id) == [b.id]
    with pytest.raises(DependencyCycle):
        tm.add_dependency(b.id, a.id, tm.owner)                                    # direct cycle
    tm.remove_dependency(a.id, b.id, tm.owner)
    tm.remove_dependency(a.id, b.id, tm.owner)                                     # removing twice is harmless
    assert tm.deps.direct(a.id) == []


def test_cancellation_rules_and_history(tm, proj):
    t = mk(tm, proj)
    assert tm.transition(t.id, S.CANCELLED, tm.owner, "no longer needed").status == S.CANCELLED
    with pytest.raises(InvalidTransition):
        tm.transition(t.id, S.CANCELLED, tm.owner, "again")                        # already cancelled
    with pytest.raises(InvalidTransition):
        tm.submit(t.id, tm.owner)                                                  # cancelled is terminal
    notes = [h.note for h in tm.history(t.id, tm.owner)]
    assert "no longer needed" in notes


def test_a_completed_task_cannot_be_cancelled(tm, proj):
    t = mk(tm, proj)
    tm.submit(t.id, tm.owner)
    tm.assign(t.id, "game_designer", tm.owner)
    tm.refresh(t.project_id)
    tm.transition(t.id, S.IN_PROGRESS, tm.owner)
    tm.transition(t.id, S.REVIEW, tm.owner)
    tm.transition(t.id, S.COMPLETED, tm.owner, "ok")
    with pytest.raises(InvalidTransition):
        tm.transition(t.id, S.CANCELLED, tm.owner, "too late")


def test_edits_validate_and_status_cannot_be_edited_directly(tm, proj):
    t = mk(tm, proj)
    assert tm.update_task(t.id, tm.owner, title="renamed").title == "renamed"
    assert tm.set_priority(t.id, TaskPriority.HIGH, tm.owner).priority == TaskPriority.HIGH
    with pytest.raises(ValidationFailed):
        tm.update_task(t.id, tm.owner, title="   ")
    with pytest.raises(ValidationFailed):
        tm.update_task(t.id, tm.owner, status="completed")                        # must go through transition()
    assert tm.get_task(t.id, tm.owner).status == S.DRAFT


def test_project_name_and_description_have_length_limits(tm):
    with pytest.raises(ValidationFailed):
        tm.create_project("x" * 201)
    with pytest.raises(ValidationFailed):
        tm.create_project("ok", "d" * 20_001)
    with pytest.raises(ValidationFailed):
        tm.create_project("   ")
    assert tm.create_project("x" * 200).name == "x" * 200
    assert [p.name for p in tm.list_projects() if len(p.name) > 200] == []
