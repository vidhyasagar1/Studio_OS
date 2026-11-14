"""Project data of the production area (deliverables, release plans, quality gates, Unity records, recovery checkpoints) is read through
`ScopedReads`, which enforces project visibility in the BACKEND. Independent of any dashboard selector or hidden control."""
import re
from pathlib import Path

import pytest

from studioos.core.exceptions import PermissionDenied
from tests.security.test_insights_visibility import person  # noqa: F401


@pytest.fixture
def world(orch):
    o, op = orch, orch.people.operator
    secret = o.projects.create_project("Secret Studio", "d", op)
    legacy = o.tasks.create_project("Legacy Open")
    d = o.deliverables.create(secret.id, "research_report", "ZQDELIVERABLE", op, content="ZQDELBODY")
    plan = o.releases.create(secret.id, "9.9.9", op)
    cp = o.recovery.checkpoint(secret.id, "ZQCHECKPOINT")
    o.quality.evaluate(secret.id, o.quality.gate_types()[0], op)
    open_d = o.deliverables.create(legacy.id, "research_report", "LEGACY-DELIVERABLE", op, content="x")
    outsider = person(o, "Olive Outsider", "viewer")
    return o, op, outsider, secret, legacy, d, plan, cp, open_d


def calls(R, secret, d, plan, cp):
    return {
        "deliverables": lambda: R.deliverables(secret.id), "versions": lambda: R.deliverable_versions(d.id),
        "reviews": lambda: R.deliverable_reviews(d.id), "unaccepted": lambda: R.unaccepted_completed_tasks(secret.id),
        "releases": lambda: R.releases(secret.id), "readiness": lambda: R.release_readiness(plan.id),
        "quality": lambda: R.quality_status(secret.id), "unity_project": lambda: R.unity_project(secret.id),
        "unity_assets": lambda: R.unity_assets(secret.id), "unity_runs": lambda: R.unity_runs(secret.id),
        "unity_builds": lambda: R.unity_builds(secret.id), "unity_tests": lambda: R.unity_test_runs(secret.id),
        "failure_report": lambda: R.failure_report(secret.id), "partial_work": lambda: R.partial_work(secret.id),
        "checkpoints": lambda: R.checkpoints(secret.id), "validate_cp": lambda: R.validate_checkpoint(cp),
    }


def test_members_can_read_and_the_data_is_really_there(world):
    o, op, outsider, secret, legacy, d, plan, cp, _ = world
    R = o.reads(op)
    assert [x.title for x in R.deliverables(secret.id)] == ["ZQDELIVERABLE"]       # positive control
    assert R.releases(secret.id)[0].version == "9.9.9"
    assert R.checkpoints(secret.id)[0]["label"] == "ZQCHECKPOINT"
    for name, call in calls(R, secret, d, plan, cp).items():
        call()                                                                       # none of them raise for a member


@pytest.mark.parametrize("who", ["outsider", "anonymous"])
def test_non_members_are_refused_by_every_scoped_read(world, who):
    o, op, outsider, secret, legacy, d, plan, cp, _ = world
    R = o.reads(outsider if who == "outsider" else None)
    for name, call in calls(R, secret, d, plan, cp).items():
        with pytest.raises(PermissionDenied):
            call()
    with pytest.raises(PermissionDenied):
        R.inspect_failed_task(1)


def test_denied_reads_are_audited_for_signed_in_callers(world):
    o, op, outsider, secret, *_ = world
    before = len(o.audit.query(action_prefix="project.access_denied", limit=500))
    with pytest.raises(PermissionDenied):
        o.reads(outsider).deliverables(secret.id)
    assert len(o.audit.query(action_prefix="project.access_denied", limit=500)) == before + 1


def test_forged_and_revoked_callers_are_refused(world):
    o, op, outsider, secret, *_ = world
    from dataclasses import replace
    try:
        forged = replace(op, role="owner", id="Someone Else")
    except TypeError:
        forged = op.model_copy(update={"id": "Someone Else"})
    with pytest.raises(PermissionDenied):
        o.reads(forged).deliverables(secret.id)


def test_revoked_membership_is_refused_immediately(world):
    o, op, outsider, secret, *_ = world
    o.access.add_member(secret.id, outsider.id, "viewer", op)
    assert o.reads(outsider).deliverables(secret.id)                                  # member: allowed
    o.access.remove_member(secret.id, outsider.id, op)
    with pytest.raises(PermissionDenied):
        o.reads(outsider).deliverables(secret.id)                                     # same session, membership revoked


def test_legacy_open_project_stays_readable_signed_out(world):
    o, op, outsider, secret, legacy, d, plan, cp, open_d = world
    assert [x.title for x in o.reads(None).deliverables(legacy.id)] == ["LEGACY-DELIVERABLE"]   # documented rule 10i


def test_dashboard_views_do_not_use_the_raw_production_services_for_reads():
    """The views must read project data only through o.reads(principal) (ScopedReads)."""
    raw = re.compile(r"\bo\.(deliverables|releases|quality|unity|unity_registry|recovery)\."
                     r"(list|get|versions|reviews|status|readiness|builds|test_runs|assets|find|runs|failure_report|partial_work|"
                     r"checkpoints|validate_checkpoint|inspect_failed_task|unaccepted_completed_tasks)\(")
    bad = []
    for f in (Path(__file__).parents[2] / "src/studioos/dashboard").rglob("*.py"):
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if raw.search(line):
                bad.append(f"{f.name}:{n}: {line.strip()[:80]}")
    assert not bad, bad


# ------------------------------------------------------------------ budget, workflows, scheduler, executions, project records
@pytest.fixture
def world2(orch):
    from studioos.core.models import BudgetCategory
    o, op, appr = orch, orch.people.operator, orch.people.approver
    s = o.projects.create_project("Secret Studio", "d", op)
    o.access.add_member(s.id, "Alice Approver", "admin", op)
    t = o.tasks.create_task(s.id, "ZQTASK", "d", acceptance_criteria=["c"], actor=op)
    o.tasks.submit(t.id, op)
    run = o.workflows.initialize("GAME_PRODUCTION", s.id, op, "planning_only")
    o.workflows.start(run.id, op)
    o.budget.set_approved_budget(s.id, 500, appr)
    o.budget.add_planned(s.id, 5, BudgetCategory.TESTING, "ZQPLANNED", actor=op)
    o.projects.add_milestone(s.id, "ZQMILE", op)
    return o, op, person(o, "Olive Outsider", "viewer"), s, t, run


def calls2(R, s, t, run):
    return {
        "budget_summary": lambda: R.budget_summary(s.id), "budget_report": lambda: R.budget_report(s.id),
        "budget_reservations": lambda: R.budget_reservations(s.id), "budget_entries": lambda: R.budget_entries(s.id),
        "budget_allocations": lambda: R.budget_allocations(s.id), "budget_rejections": lambda: R.budget_rejections(s.id),
        "budget_usage": lambda: R.budget_usage_records(s.id), "finance": lambda: R.finance(s.id),
        "workflow_runs": lambda: R.workflow_runs(s.id), "workflow_progress": lambda: R.workflow_progress(run.id),
        "workflow_outcomes": lambda: R.workflow_outcomes(run.id), "workflow_checkpoints": lambda: R.workflow_checkpoints(run.id),
        "workflow_events": lambda: R.workflow_events(run.id), "scheduler_decisions": lambda: R.scheduler_decisions(s.id),
        "task_executions": lambda: R.task_executions(t.id), "task_lifecycle": lambda: R.task_lifecycle(t.id),
        "director_report": lambda: R.director_report(s.id), "milestones": lambda: R.milestones(s.id),
        "members": lambda: R.members(s.id), "membership_history": lambda: R.membership_history(s.id),
        "project_health": lambda: R.project_health(s.id),
    }


def test_member_reads_budget_workflow_and_project_records(world2):
    o, op, outsider, s, t, run = world2
    R = o.reads(op)
    assert R.budget_summary(s.id).approved is not None and R.workflow_runs(s.id)           # positive control: the data is there
    assert [m.name for m in R.milestones(s.id)] == ["ZQMILE"]
    for name, call in calls2(R, s, t, run).items():
        call()


@pytest.mark.parametrize("who", ["outsider", "anonymous"])
def test_non_members_are_refused_budget_workflow_and_project_reads(world2, who):
    o, op, outsider, s, t, run = world2
    R = o.reads(outsider if who == "outsider" else None)
    for name, call in calls2(R, s, t, run).items():
        with pytest.raises(PermissionDenied):
            call()


def test_views_use_scoped_reads_for_every_project_scoped_read():
    raw = re.compile(r"\bo\.(budget\.(summary|report|reservations|entries|allocations|rejections|usage_records)"
                     r"|workflows\.(list_runs|progress|outcomes|checkpoints|events_for)"
                     r"|scheduler\.decisions|executions\.(list_for_task|lifecycle)|director\.studio_report|insights\.(finance|project_health)"
                     r"|projects\.milestones|access\.(members|history))\(")
    bad = []
    for f in (Path(__file__).parents[2] / "src/studioos/dashboard").rglob("*.py"):
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if raw.search(line):
                bad.append(f"{f.name}:{n}: {line.strip()[:90]}")
    assert not bad, bad


# ------------------------------------------------------------- agent execution history and memory review queue
@pytest.fixture
def world3(orch):
    from studioos.core.models import MemoryScope
    o, op = orch, orch.people.operator
    secret = o.projects.create_project("Secret Studio", "d", op)
    t = o.tasks.create_task(secret.id, "ZQEXEC", "d", acceptance_criteria=["c"], actor=op)
    o.tasks.submit(t.id, op)
    o.tasks.assign(t.id, "game_designer", op)
    o.tasks.refresh(secret.id, op)
    o.scheduler.run(secret.id, op, provider="deterministic", limit=1)
    e = o.memory.create(MemoryScope.PROJECT, "game_design", "zq-key", "ZQBODY", title="ZQDUE", project_id=secret.id, principal=op)
    o.conn.execute("UPDATE memory_entries SET review_after='2000-01-01T00:00:00+00:00' WHERE id=?", (e.id,))
    o.conn.commit()
    return o, op, person(o, "Olive Outsider", "viewer"), secret


def test_agent_execution_history_only_covers_visible_projects(world3):
    o, op, outsider, secret = world3
    assert o.reads(op).agent_executions("game_designer"), "positive control: the member sees the execution"
    assert o.reads(outsider).agent_executions("game_designer") == []
    assert o.reads(None).agent_executions("game_designer") == []


def test_memory_review_queue_does_not_count_other_projects(world3):
    o, op, outsider, secret = world3
    assert [e.title for e in o.reads(op).memory_due_for_review(None)] == ["ZQDUE"]          # positive control
    assert o.reads(outsider).memory_due_for_review(None) == []                             # project_id None: raw query returns all
    assert o.reads(None).memory_due_for_review(None) == []
    with pytest.raises(PermissionDenied):
        o.reads(outsider).memory_due_for_review(secret.id)


def test_views_run_no_raw_sql_and_no_raw_review_queue():
    bad = []
    for f in (Path(__file__).parents[2] / "src/studioos/dashboard").rglob("*.py"):
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\bo\.conn\.execute\(|\bo\.memory\.due_for_review\(", line):
                bad.append(f"{f.name}:{n}")
    assert not bad, bad


@pytest.mark.parametrize("role", ["viewer", "reviewer", "operator", "admin"])
def test_every_project_role_can_read_and_a_removed_member_cannot(world2, role):
    o, op, outsider, s, t, run = world2
    o.access.add_member(s.id, outsider.id, role, op)
    for name, call in calls2(o.reads(outsider), s, t, run).items():
        call()                                                       # every role holds "view": all reads work
    o.access.remove_member(s.id, outsider.id, op)
    for name, call in calls2(o.reads(outsider), s, t, run).items():
        with pytest.raises(PermissionDenied):
            call()


# --------------------------------------------------- the dashboard may call ONLY service methods that were reviewed for authorization
REVIEWED_VIEW_CALLS = {
    # writes: each service authorises and audits the operation itself (verified principal + project role + policy)
    "access": {"add_member", "remove_member", "set_access_mode", "set_role", "transition_to_members", "visible_project_ids"},
    "agents": {"activate", "deactivate", "list", "pause", "resume"},
    "approvals": {"decide", "request", "revoke"},
    "audit": {"create_checkpoint", "export_anchor", "log", "verify_against_anchor", "verify_integrity", "verify_integrity_as"},
    "backups": {"apply_retention", "create", "list", "restore", "verify"},
    "budget": {"add_actual", "add_planned", "add_usage_record", "release_reservation", "reserve", "set_approved_budget", "set_category_limit"},
    "deliverables": {"create", "request_revision_of_approved", "review", "submit"},
    "executions": {"attest_ai_result", "run", "schedule", "verify"},
    "projects": {"add_milestone", "create_project", "set_execution_mode", "update_profile"},
    "provider_activation": {"activate", "grant_project_permission", "request_activation", "revoke_activation"},
    "quality": {"evaluate"}, "recovery": {"cancel_task", "resume"},
    "releases": {"attach_build", "clear_for_publish", "create", "mark_candidate", "request_release_approval", "set_item"},
    "scheduler": {"autonomous_tick", "preview", "run"},          # preview takes the caller's principal
    "tasks": {"add_dependency", "archive_task", "assign", "create_task", "reassign", "refresh", "set_approval_requirement",
              "set_project_status", "set_result", "submit", "transition"},
    # every one authorizes in the backend (DeletionService) from the verified principal; the dialogs only pass the typed confirmation
    "deletion": {"delete_milestone", "delete_project", "delete_release_plan", "delete_task", "project_inventory", "reset_inventory",
                 "reset_workspace", "task_inventory"},
    "unity": {"ingest_test_results"}, "unity_registry": {"add_asset", "inspect", "register", "set_asset_status"},
    "unity_runner": {"run_build", "run_tests"},
    "workflows": {"begin_stage", "cancel", "checkpoint", "definition_versions", "fail_stage", "initialize", "pause", "record_outcome",
                  "recover", "register_definitions", "resume", "retry_stage", "start", "switch_mode"},
    # reads that take the caller's principal (visibility enforced inside) or are studio-wide by design (no project data)
    "director": {"collaboration_map", "decide_plan", "get_plan", "instantiate", "instantiate_plan", "parallel_batch", "plan_objective",
                 "plans", "prepare_approval_requests", "propose_plan"},
    "insights": {"approvals", "audit_events", "board_from", "next_actions", "overview", "pending_approvals", "project_agents",
                 "provider_status", "workforce"},
    "memory": {"conflict_report", "create", "dismiss_conflict", "history", "list", "resolve_conflict", "retrieve", "review", "supersede",
               "update", "verification_history", "verify"},
    "messaging": {"visible_messages"}, "reports": {"project_report", "quality_report", "save", "studio_report", "to_markdown"},
    "tasks_reads": {"get_task", "history", "list_projects", "list_tasks", "readiness", "waiting_approval"},
    "identity": {"authenticate", "create_operator", "deactivate_operator", "describe_operator", "is_valid", "list_operators",
                 "operator_count", "permissions_of", "reactivate_operator", "revoke_operator_sessions", "revoke_session", "set_role"},
    "security": {"governance", "login_failures", "operators", "project_access", "security_events", "system_health"},
    "providers": {"get", "list"}, "workflow_registry": {"get", "list"}, "settings": {"public_dict"}, "fs": {"roots"},
    "unity_runner_status": {"status"},
}
REVIEWED_VIEW_CALLS["tasks"] |= REVIEWED_VIEW_CALLS.pop("tasks_reads")
REVIEWED_VIEW_CALLS["unity_runner"] |= REVIEWED_VIEW_CALLS.pop("unity_runner_status")


def test_dashboard_views_call_only_reviewed_service_methods():
    """Every `o.<service>.<method>(` in the dashboard must be in the reviewed set above. A new call (for example a new raw project read)
    fails here until someone reviews its authorization and either routes it through ScopedReads or adds it to the set with a reason."""
    found: dict[str, set[str]] = {}
    for f in (Path(__file__).parents[2] / "src/studioos/dashboard").rglob("*.py"):
        for m in re.finditer(r"\bo\.([a-z_]+)\.([a-z_]+)\(", f.read_text(encoding="utf-8")):
            found.setdefault(m.group(1), set()).add(m.group(2))
    found.pop("reads", None)
    unreviewed = {svc: sorted(names - REVIEWED_VIEW_CALLS.get(svc, set())) for svc, names in found.items()
                  if names - REVIEWED_VIEW_CALLS.get(svc, set())}
    assert not unreviewed, f"unreviewed service calls in dashboard views: {unreviewed}"


def test_scoped_provider_and_transition_reads_refuse_non_members(orch):
    op = orch.people.operator
    s = orch.projects.create_project("Secret Studio", "d", op)
    out = person(orch, "Olive Outsider", "viewer")
    R = orch.reads(out)
    for call in (lambda: R.provider_readiness("anthropic", s.id), lambda: R.active_activation(s.id, "anthropic"),
                 lambda: R.transition_report(s.id)):
        with pytest.raises(PermissionDenied):
            call()
    with pytest.raises(PermissionDenied):
        orch.reads(None).provider_readiness("anthropic", s.id)
    assert orch.reads(op).provider_readiness("anthropic", s.id) is not None
