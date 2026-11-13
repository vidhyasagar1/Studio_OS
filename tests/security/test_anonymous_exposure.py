"""Every dashboard page, rendered as an ANONYMOUS visitor, a global viewer with no membership and a member of a DIFFERENT project,
must not show anything belonging to a members-only project. The page text is scanned for distinctive markers planted in every module
(tasks, memory, approvals, budget, milestones, workflow runs). Regression for the Board view leaking tasks to signed-out visitors."""
import re

import pytest

pytest.importorskip("streamlit")
from tests.integration.test_dashboard import PAGES, make  # noqa: E402

SECRET_PROJECT = "ZQSECRETPROJ"
MARKERS = {
    "project": SECRET_PROJECT,
    "pending task": "ZQTASKPENDING", "in-progress task": "ZQTASKINPROG", "assigned task": "ZQTASKASSIGNED", "draft task": "ZQTASKDRAFT",
    "memory": "ZQMEMORYTITLE", "memory body": "ZQMEMORYBODY",
    "approval": "ZQAPPROVALSUBJ", "budget note": "ZQPLANNEDDESC", "milestone": "ZQMILESTONE", "description": "ZQPROJDESC",
    "deliverable": "ZQDELIVERABLE", "deliverable body": "ZQDELBODY", "checkpoint": "ZQCHECKPOINT",
}

SEED = f'''
from studioos.core.models import ActionCategory, BudgetCategory, MemoryScope, TaskStatus
op, appr = o.people.operator, o.people.approver
p = o.projects.create_project("{SECRET_PROJECT}", "ZQPROJDESC", op)
o.access.add_member(p.id, "Alice Approver", "admin", op)
t1 = o.tasks.create_task(p.id, "ZQTASKPENDING", "d", acceptance_criteria=["c"], actor=op); o.tasks.submit(t1.id, op)
t2 = o.tasks.create_task(p.id, "ZQTASKASSIGNED", "d", acceptance_criteria=["c"], actor=op); o.tasks.submit(t2.id, op)
o.tasks.assign(t2.id, "game_designer", op)
t3 = o.tasks.create_task(p.id, "ZQTASKINPROG", "d", acceptance_criteria=["c"], actor=op); o.tasks.submit(t3.id, op)
o.tasks.assign(t3.id, "game_designer", op)
o.tasks.refresh(p.id, op)
o.tasks.transition(t3.id, TaskStatus.IN_PROGRESS, op)
o.tasks.create_task(p.id, "ZQTASKDRAFT", "d", acceptance_criteria=["c"], actor=op)
o.memory.create(MemoryScope.PROJECT, "game_design", "k1", "ZQMEMORYBODY", title="ZQMEMORYTITLE", project_id=p.id, principal=op)
o.approvals.request(ActionCategory.DESTRUCTIVE_OP, "ZQAPPROVALSUBJ", op, project_id=p.id)
o.budget.set_approved_budget(p.id, 777, appr)
o.budget.add_planned(p.id, 5, BudgetCategory.TESTING, "ZQPLANNEDDESC", actor=op)
o.projects.add_milestone(p.id, "ZQMILESTONE", op)
run = o.workflows.initialize("GAME_PRODUCTION", p.id, op, "planning_only"); o.workflows.start(run.id, op)
o.deliverables.create(p.id, "research_report", "ZQDELIVERABLE", op, content="ZQDELBODY")
o.recovery.checkpoint(p.id, "ZQCHECKPOINT")
other = o.projects.create_project("Other Members Project", "x", op)
o.access.add_member(other.id, "Vera Viewer", "viewer", op)
'''


def rendered_text(at) -> str:
    """Everything the page shows: element values, dataframe cells, widget options and labels."""
    parts: list[str] = []

    def walk(node):
        for el in getattr(node, "children", {}).values():
            walk(el)
        value = getattr(node, "value", None)
        if value is not None and not callable(value):
            try:
                parts.append(value.to_string() if hasattr(value, "to_string") else str(value))
            except Exception:                                                       # a widget value we cannot stringify
                pass
        for attr in ("options", "label", "body", "proto"):
            v = getattr(node, attr, None)
            if v is not None and not callable(v):
                parts.append(str(v))
    walk(at.main)
    walk(at.sidebar)
    return re.sub(r"\\(.)", r"\1", " ".join(parts))                                # markdown escapes: ZQ\-X -> ZQ-X


def scan(text: str) -> list[str]:
    return [name for name, marker in MARKERS.items() if marker in text]


def open_board(at):
    for r in at.radio:
        if r.key == "tk_view":
            r.set_value("Board")
    return at.run()


@pytest.mark.parametrize("actor", ["", "viewer", "approver"])
@pytest.mark.parametrize("page", [p for p in PAGES if p not in ("settings",)])
def test_no_page_shows_members_only_project_data_to_non_members(tmp_path, page, actor):
    seed = SEED if actor != "approver" else SEED                                    # approver: global role, NOT a member of the secret project
    seed = seed.replace('o.access.add_member(p.id, "Alice Approver", "admin", op)\n', "") if actor == "approver" else seed
    if actor == "approver":
        seed = seed.replace("o.budget.set_approved_budget(p.id, 777, appr)\n", "").replace(
            'o.budget.add_planned(p.id, 5, BudgetCategory.TESTING, "ZQPLANNEDDESC", actor=op)\n', "")
    at = make(tmp_path, page, actor=actor, seed=seed).run()
    if page == "tasks":
        at = open_board(at)
    assert not at.exception, (page, actor, at.exception)
    leaked = scan(rendered_text(at))
    assert not leaked, f"page '{page}' leaked {leaked} to actor '{actor or 'anonymous'}'"


def test_the_marker_scanner_itself_works(tmp_path):
    """A member must see the data: otherwise a 'no leak' result could just mean the scanner or the seed is broken."""
    at = make(tmp_path, "tasks", actor="operator", seed=SEED).run()
    at = open_board(at)
    found = scan(rendered_text(at))
    assert "pending task" in found or "assigned task" in found, found
