"""Seed helpers for the WP10 dashboard tests (imported by the generated AppTest scripts and by the tests)."""
from studioos.core.models import TaskStatus as S

STAGES_TO_QA = ("research_market", "creative_direction", "game_concept", "game_design", "narrative_design", "worldbuilding",
                "technical_design", "production_planning", "implementation", "quality_assurance")


def matrix_project(o, name="Matrix game"):
    """A members-only project: Oscar Operator owns it, the studio owner is an admin, Alice Approver a reviewer, Vera Viewer a viewer."""
    p = o.projects.create_project(name, "", o.people.operator)
    o.access.add_member(p.id, o.people.owner.id, "admin", o.people.operator)
    o.access.add_member(p.id, "Alice Approver", "reviewer", o.people.operator)
    o.access.add_member(p.id, "Vera Viewer", "viewer", o.people.operator)
    return p


def with_everything(o):
    """Project + a stored plan + a budget with a limit + a QA-completed run + a message-less agent: every page has something to show."""
    p = matrix_project(o)
    o.budget.set_approved_budget(p.id, 1000, o.people.approver)
    o.budget.set_category_limit(p.id, "asset", 300, o.people.approver)
    o.director.propose_plan(p.id, "Plan the <b>first</b> level", o.people.operator)
    run = o.workflows.initialize("GAME_PRODUCTION", p.id, o.people.operator, "manual_execution", {"assets_in_scope": False})
    o.workflows.start(run.id, o.people.operator)
    for stage in STAGES_TO_QA:
        for st in (S.IN_PROGRESS, S.REVIEW, S.COMPLETED):
            o.tasks.transition(o.workflows.task_for_stage(run.id, stage), st, o.people.operator)
    return p, run
