"""Phase 8: project profile and modes, deliverables, quality gates, release governance, recovery, Director,
pipeline A-J and multi-project isolation. Synthetic data and deterministic providers only."""
import sqlite3

import pytest

from studioos.core.exceptions import (ApprovalRequired, AuthenticationError, ConflictError, PermissionDenied,
                                      ProviderDisabled, ValidationFailed)
from studioos.core.models import ActionCategory, TaskStatus as S
from studioos.production.recovery import classify
from tests.unit.test_unity_phase7 import make_unity   # synthetic Unity project builder


@pytest.fixture
def proj(orch):
    return orch.tasks.create_project("Relic Quest")


def draft(o, proj, type="game_design_document", title="GDD", content="x" * 300, actor=None):
    return o.deliverables.create(proj.id, type, title, actor or o.people.operator, content=content)


def approve(o, d):
    o.deliverables.submit(d.id, o.people.operator)
    # a different human approves: the author or submitter may not approve their own deliverable while another eligible reviewer exists
    return o.deliverables.review(d.id, "approved", o.people.approver)


# ------------------------------------------------------------ profile and modes
def test_project_profile_defaults_and_validated_edits(orch, proj):
    assert (proj.platform, proj.engine, proj.production_stage) == ("PC (Steam)", "Unity 2022.3 LTS", "research")
    p = orch.projects.update_profile(proj.id, orch.people.operator, genre="RPG", description="A relic hunt",
                                     production_stage="design")
    assert (p.genre, p.production_stage) == ("RPG", "design")
    for bad in ({"production_stage": "launched"}, {"genre": "x" * 3000}, {"status": "closed"}, {"name": " "}):
        with pytest.raises(ValidationFailed):
            orch.projects.update_profile(proj.id, orch.people.operator, **bad)
    for who in (orch.people.viewer, orch.agent_principal("ceo_studio_director"), "Vidhya"):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            orch.projects.update_profile(proj.id, who, genre="Hack")
    assert orch.tasks.get_project(proj.id).genre == "RPG"


def test_milestones_validate_dates_and_are_per_project(orch, proj):
    m = orch.projects.add_milestone(proj.id, "Vertical slice", orch.people.operator, "2027-03-01")
    with pytest.raises(ValidationFailed):
        orch.projects.add_milestone(proj.id, "Bad", orch.people.operator, "03/01/2027")
    with pytest.raises(ConflictError):
        orch.projects.add_milestone(proj.id, "Vertical slice", orch.people.operator)
    orch.projects.set_milestone_status(m.id, "done", orch.people.operator)
    other = orch.tasks.create_project("Other")
    assert orch.projects.milestones(other.id) == []
    assert [x.status for x in orch.projects.milestones(proj.id)] == ["done"]


def test_execution_modes_there_is_no_unrestricted_mode_and_widening_needs_an_owner(orch, proj):
    with pytest.raises(ValidationFailed, match="unrestricted"):
        orch.projects.set_execution_mode(proj.id, "unrestricted", orch.people.owner)
    with pytest.raises(PermissionDenied):
        orch.projects.set_execution_mode(proj.id, "bounded_local", orch.people.operator)
    assert orch.projects.set_execution_mode(proj.id, "planning_only", orch.people.operator).execution_mode == "planning_only"
    assert orch.projects.set_execution_mode(proj.id, "bounded_local", orch.people.owner).execution_mode == "bounded_local"
    assert orch.audit.query(action_prefix="project.execution_mode_changed")[0].project_id == proj.id


def test_planning_only_mode_blocks_scheduler_execution(orch):
    p = orch.tasks.create_project("Plan only")
    t = orch.tasks.create_task(p.id, "T", acceptance_criteria=["x"], assignee_agent_id="game_designer")
    orch.tasks.submit(t.id)
    orch.tasks.refresh(p.id)
    orch.projects.set_execution_mode(p.id, "planning_only", orch.people.operator)
    with pytest.raises(PermissionDenied, match="planning_only"):
        orch.scheduler.run(p.id, orch.people.operator)
    assert orch.executions.list_for_task(t.id) == []


def test_bounded_local_autonomy_is_one_task_local_provider_and_stops_at_human_review(orch):
    p = orch.tasks.create_project("Autonomy")
    ids = []
    for i in range(3):
        t = orch.tasks.create_task(p.id, f"T{i}", acceptance_criteria=["x"], assignee_agent_id="game_designer")
        orch.tasks.submit(t.id)
        ids.append(t.id)
    orch.tasks.refresh(p.id)
    with pytest.raises(PermissionDenied, match="bounded_local"):          # default supervised: no unattended runs
        orch.scheduler.autonomous_tick(p.id)
    orch.projects.set_execution_mode(p.id, "bounded_local", orch.people.owner)
    with pytest.raises(PermissionDenied, match="local providers"):
        orch.scheduler.autonomous_tick(p.id, provider="external_api")
    r = orch.scheduler.autonomous_tick(p.id)
    assert len([x for x in r["results"] if "execution_id" in x]) == 1       # bounded to ONE task per tick
    statuses = [orch.tasks.get_task(i).status for i in ids]
    assert statuses.count(S.REVIEW) == 1 and S.COMPLETED not in statuses    # a human still decides


# ------------------------------------------------------------------ deliverables
def test_deliverable_versions_review_history_and_immutability(orch, proj):
    d = draft(orch, proj)
    assert d.status == "draft" and d.current_version == 1
    d = orch.deliverables.new_version(d.id, orch.agent_principal("game_designer"), content="v2 " + "y" * 300)
    assert d.current_version == 2
    orch.deliverables.submit(d.id, orch.agent_principal("game_designer"))
    d = orch.deliverables.review(d.id, "revision_requested", orch.people.operator, "needs combat section")
    assert d.status == "revision"
    d = orch.deliverables.new_version(d.id, orch.people.operator, content="v3 " + "z" * 300)
    orch.deliverables.submit(d.id, orch.people.operator)
    d = orch.deliverables.review(d.id, "approved", orch.people.approver)
    assert d.status == "approved" and d.approved_version == 3
    assert [v.version for v in orch.deliverables.versions(d.id)] == [1, 2, 3]
    assert [r["decision"] for r in orch.deliverables.reviews(d.id)] == [
        "submitted", "revision_requested", "submitted", "approved"]
    with pytest.raises(sqlite3.DatabaseError, match="immutable"):
        orch.conn.execute("UPDATE deliverable_versions SET content='tampered' WHERE deliverable_id=?", (d.id,))
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        orch.conn.execute("DELETE FROM deliverable_reviews WHERE deliverable_id=?", (d.id,))


def test_approved_deliverables_cannot_be_silently_replaced(orch, proj):
    d = approve(orch, draft(orch, proj))
    with pytest.raises(ValidationFailed, match="request a revision"):
        orch.deliverables.new_version(d.id, orch.people.operator, content="sneaky")
    with pytest.raises(sqlite3.DatabaseError, match="approved deliverable"):
        orch.conn.execute("UPDATE deliverables SET current_version=9 WHERE id=?", (d.id,))
    with pytest.raises(sqlite3.DatabaseError, match="approved deliverable"):
        orch.conn.execute("UPDATE deliverables SET status='draft' WHERE id=?", (d.id,))
    with pytest.raises(ValidationFailed):
        orch.deliverables.request_revision_of_approved(d.id, orch.people.operator, " ")
    d = orch.deliverables.request_revision_of_approved(d.id, orch.people.operator, "scope changed")
    assert d.status == "revision" and d.approved_version == 1          # the approved version stays on record


def test_agents_draft_and_submit_but_never_review(orch, proj):
    agent = orch.agent_principal("game_designer")
    d = orch.deliverables.create(proj.id, "game_design_document", "Agent GDD", agent, content="draft")
    assert d.agent_id == "game_designer" and orch.deliverables.versions(d.id)[0].author_type == "agent"
    orch.deliverables.submit(d.id, agent)
    for who in (agent, orch.people.viewer, "Vidhya", None):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            orch.deliverables.review(d.id, "approved", who)
    assert orch.deliverables.get(d.id).status == "in_review"
    with pytest.raises(ValidationFailed, match="note"):
        orch.deliverables.review(d.id, "rejected", orch.people.operator)


def test_deliverable_validation_and_project_isolation(orch, proj):
    other = orch.tasks.create_project("Other")
    t_other = orch.tasks.create_task(other.id, "Other task", acceptance_criteria=["x"])
    with pytest.raises(PermissionDenied, match="different project"):
        orch.deliverables.create(proj.id, "qa_report", "Cross", orch.people.operator, content="x", task_id=t_other.id)
    with pytest.raises(ValidationFailed):
        orch.deliverables.create(proj.id, "mystery", "T", orch.people.operator, content="x")
    with pytest.raises(ValidationFailed):
        orch.deliverables.create(proj.id, "qa_report", "T", orch.people.operator)
    draft(orch, proj, title="Same")
    with pytest.raises(ConflictError):
        draft(orch, proj, title="Same")
    draft(orch, other, title="Same")                                  # same title is fine in another project
    assert len(orch.deliverables.list(proj.id)) == 1 and len(orch.deliverables.list(other.id)) == 1


def test_task_completion_is_not_quality_approval(orch, proj):
    t = orch.tasks.create_task(proj.id, "Write GDD", acceptance_criteria=["x"], assignee_agent_id="game_designer")
    orch.tasks.submit(t.id)
    orch.tasks.refresh(proj.id)
    orch.tasks.transition(t.id, S.IN_PROGRESS, orch.people.operator)
    orch.tasks.transition(t.id, S.REVIEW, orch.people.operator)
    d = orch.deliverables.create(proj.id, "game_design_document", "GDD", orch.people.operator, content="x", task_id=t.id)
    orch.tasks.transition(t.id, S.COMPLETED, orch.people.operator)
    assert orch.deliverables.unaccepted_completed_tasks(proj.id) == [
        {"task_id": t.id, "task": "Write GDD", "deliverable_id": d.id, "deliverable_status": "draft"}]
    assert any("not approved" in r for r in orch.director.monitor(proj.id)["recommendations"])
    approve(orch, d)
    assert orch.deliverables.unaccepted_completed_tasks(proj.id) == []


# ---------------------------------------------------------------- quality gates
def test_gates_have_measurable_criteria_and_fail_without_evidence(orch, proj):
    g = orch.quality.evaluate(proj.id, "design_completeness", orch.people.operator)
    assert g.status == "failed" and [r["passed"] for r in g.results] == [False, False]
    assert all(r["detail"] for r in g.results)
    approve(orch, draft(orch, proj, content="short"))                  # approved, but too short (< 200 chars)
    g = orch.quality.evaluate(proj.id, "design_completeness", orch.people.operator)
    assert g.status == "failed" and g.results[0]["passed"] and not g.results[1]["passed"]


def test_gate_passes_only_when_every_criterion_passes(orch, proj):
    approve(orch, draft(orch, proj, content="g" * 400))
    assert orch.quality.evaluate(proj.id, "design_completeness", orch.people.operator).status == "passed"
    assert orch.quality.evaluate(proj.id, "technical_design_review", orch.people.operator).status == "failed"
    approve(orch, draft(orch, proj, type="technical_design_document", title="TDD", content="t"))
    assert orch.quality.evaluate(proj.id, "technical_design_review", orch.people.operator).status == "passed"


def test_agents_and_strings_cannot_evaluate_gates_and_gates_are_per_project(orch, proj):
    for who in (orch.agent_principal("qa_engineer"), orch.people.viewer, "Vidhya", None):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            orch.quality.evaluate(proj.id, "design_completeness", who)
    other = orch.tasks.create_project("Other")
    approve(orch, draft(orch, proj, content="g" * 400))
    orch.quality.evaluate(proj.id, "design_completeness", orch.people.operator)
    assert orch.quality.get(other.id, "design_completeness").status == "pending"
    with pytest.raises(ValidationFailed):
        orch.quality.evaluate(proj.id, "vibes_check", orch.people.operator)


def test_code_and_asset_gates(orch, proj):
    c = orch.deliverables.create(proj.id, "code_proposal", "Inventory", orch.agent_principal("unity_programmer"), content="class A{}")
    assert orch.quality.evaluate(proj.id, "code_review", orch.people.operator).status == "failed"
    approve(orch, c)
    assert orch.quality.evaluate(proj.id, "code_review", orch.people.operator).status == "passed"
    a = orch.unity_registry.add_asset(proj.id, "Hero", "texture", orch.people.operator)
    orch.unity_registry.set_asset_status(a.id, "rejected", orch.people.operator)
    g = orch.quality.evaluate(proj.id, "asset_validation", orch.people.operator, {"min_approved": 1})
    assert g.status == "failed" and not g.results[1]["passed"] and not g.results[2]["passed"]


def seed_run(o, pid, kind, status, errors=0, total=None, failed=None):
    o.conn.execute(
        """INSERT INTO unity_runs (project_id,kind,status,started_at,errors,test_total,test_passed,test_failed,requested_by)
           VALUES (?,?,?,?,?,?,?,?,?)""", (pid, kind, status, "t", errors, total, (total - failed) if total else None, failed, "seed"))
    return o.conn.execute("SELECT max(id) FROM unity_runs").fetchone()[0]


def test_build_and_qa_gates_read_unity_run_evidence(orch, proj):
    assert orch.quality.evaluate(proj.id, "build_validation", orch.people.operator).status == "failed"
    seed_run(orch, proj.id, "build", "evidence_missing")
    assert orch.quality.evaluate(proj.id, "build_validation", orch.people.operator).status == "failed"
    seed_run(orch, proj.id, "build", "succeeded", errors=0)
    assert orch.quality.evaluate(proj.id, "build_validation", orch.people.operator).status == "passed"
    seed_run(orch, proj.id, "test", "failed", total=5, failed=2)
    approve(orch, draft(orch, proj, type="qa_report", title="QA 1", content="r"))
    assert orch.quality.evaluate(proj.id, "qa_acceptance", orch.people.operator).status == "failed"
    seed_run(orch, proj.id, "test", "succeeded", total=5, failed=0)
    assert orch.quality.evaluate(proj.id, "qa_acceptance", orch.people.operator).status == "passed"


# ----------------------------------------------------------------------- release
def make_release_ready(o, proj):
    approve(o, draft(o, proj, content="g" * 400))
    approve(o, draft(o, proj, type="technical_design_document", title="TDD", content="t"))
    approve(o, draft(o, proj, type="qa_report", title="QA", content="r"))
    b = seed_run(o, proj.id, "build", "succeeded")
    seed_run(o, proj.id, "test", "succeeded", total=4, failed=0)
    for g in ("design_completeness", "technical_design_review", "build_validation", "qa_acceptance"):
        o.quality.evaluate(proj.id, g, o.people.operator)
    plan = o.releases.create(proj.id, "1.0.0", o.people.operator)
    for k in plan.checklist:
        o.releases.set_item(plan.id, k, True, o.people.approver)
    o.releases.attach_build(plan.id, b, o.people.operator)
    return plan, b


def test_release_cannot_become_a_candidate_until_everything_is_evidenced(orch, proj):
    plan = orch.releases.create(proj.id, "1.0.0", orch.people.operator)
    r = orch.releases.readiness(plan.id)
    assert r["ready"] is False and len(r["blockers"]) >= 10
    with pytest.raises(ValidationFailed, match="not ready"):
        orch.releases.mark_candidate(plan.id, orch.people.operator)
    assert orch.audit.query(action_prefix="release.candidate_refused")[0].result == "denied"
    with pytest.raises(ValidationFailed):
        orch.releases.create(proj.id, "one point oh", orch.people.operator)
    with pytest.raises(ConflictError):
        orch.releases.create(proj.id, "1.0.0", orch.people.operator)


def test_qa_signoff_needs_verification_authority_and_builds_must_be_this_projects_and_successful(orch, proj):
    plan = orch.releases.create(proj.id, "1.0.0", orch.people.operator)
    with pytest.raises(PermissionDenied):
        orch.releases.set_item(plan.id, "qa_signoff", True, orch.people.viewer)
    for who in (orch.agent_principal("release_manager"), "Vidhya"):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            orch.releases.set_item(plan.id, "marketing_assets", True, who)
    other = orch.tasks.create_project("Other")
    foreign = seed_run(orch, other.id, "build", "succeeded")
    with pytest.raises(PermissionDenied, match="different project"):
        orch.releases.attach_build(plan.id, foreign, orch.people.operator)
    failed = seed_run(orch, proj.id, "build", "failed")
    with pytest.raises(ValidationFailed, match="not succeeded"):
        orch.releases.attach_build(plan.id, failed, orch.people.operator)


def test_full_release_flow_needs_a_human_approval_and_still_publishes_nothing(orch, proj):
    plan, _ = make_release_ready(orch, proj)
    assert orch.releases.readiness(plan.id) == {"ready": True, "blockers": [], "status": "draft"}
    plan = orch.releases.mark_candidate(plan.id, orch.people.operator)
    assert plan.status == "candidate"
    with pytest.raises(ValidationFailed, match="approval"):
        orch.releases.clear_for_publish(plan.id, orch.people.approver)       # no approval filed yet
    ap_id = orch.releases.request_release_approval(plan.id, orch.people.operator)
    ap = orch.approvals.get(ap_id)
    assert ap.category == ActionCategory.PRODUCTION_RELEASE and ap.risk.value == "critical" and ap.evidence
    with pytest.raises(ApprovalRequired):
        orch.releases.clear_for_publish(plan.id, orch.people.approver)       # approval still pending
    assert orch.releases.get(plan.id).status == "candidate"
    for who in (orch.people.operator, orch.agent_principal("release_manager")):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            orch.approvals.decide(ap_id, True, who)
    orch.approvals.decide(ap_id, True, orch.people.owner, "reviewed evidence")
    with pytest.raises(PermissionDenied):
        orch.releases.clear_for_publish(plan.id, orch.people.operator)       # operator lacks approve_requests
    done = orch.releases.clear_for_publish(plan.id, orch.people.approver)
    assert done.status == "approved_for_publish"
    with pytest.raises(ApprovalRequired, match="publishing is not implemented"):   # nothing can publish, even then
        orch.releases.publish(plan.id, orch.people.owner)
    with pytest.raises(ValidationFailed):
        orch.releases.set_item(plan.id, "marketing_assets", False, orch.people.operator)   # frozen
    with pytest.raises(ValidationFailed):
        orch.releases.clear_for_publish(plan.id, orch.people.approver)       # cannot be cleared twice


def test_changing_the_checklist_voids_candidacy(orch, proj):
    plan, _ = make_release_ready(orch, proj)
    orch.releases.mark_candidate(plan.id, orch.people.operator)
    assert orch.releases.set_item(plan.id, "pricing_proposal", False, orch.people.operator).status == "draft"


def test_a_completed_task_with_unapproved_deliverable_blocks_release(orch, proj):
    plan, _ = make_release_ready(orch, proj)
    t = orch.tasks.create_task(proj.id, "Art", acceptance_criteria=["x"], assignee_agent_id="art_director")
    orch.tasks.submit(t.id)
    orch.tasks.refresh(proj.id)
    orch.tasks.transition(t.id, S.IN_PROGRESS, orch.people.operator)
    orch.tasks.transition(t.id, S.REVIEW, orch.people.operator)
    orch.deliverables.create(proj.id, "asset_brief", "Brief", orch.people.operator, content="x", task_id=t.id)
    orch.tasks.transition(t.id, S.COMPLETED, orch.people.operator)
    assert any("not approved" in b for b in orch.releases.readiness(plan.id)["blockers"])


# ------------------------------------------------------------------ recovery
def test_error_classification():
    assert classify(PermissionDenied("x")) == "policy" and classify(ValidationFailed("x")) == "permanent"
    assert classify(TimeoutError()) == "transient" and classify("operation timed out") == "transient"
    assert classify(RuntimeError("weird")) == "unknown" and classify(ProviderDisabled("off")) == "permanent"


def failed_task(o, proj, error="timed out", idempotent=True):
    t = o.tasks.create_task(proj.id, "Flaky", acceptance_criteria=["x"], assignee_agent_id="game_designer")
    o.tasks.submit(t.id)
    o.tasks.refresh(proj.id)
    o.tasks.transition(t.id, S.IN_PROGRESS, o.people.operator)
    o.tasks.transition(t.id, S.FAILED, o.people.operator, "boom")
    o.recovery.record_failure(t.id, error, idempotent)
    return t


def test_retries_are_bounded_and_audited(orch, proj):
    t = failed_task(orch, proj)
    for attempt in (1, 2, 3):
        r = orch.recovery.retry_task(t.id, orch.people.operator)
        assert r["attempt"] == attempt
        orch.tasks.refresh(proj.id)
        orch.tasks.transition(t.id, S.IN_PROGRESS, orch.people.operator)
        orch.tasks.transition(t.id, S.FAILED, orch.people.operator, "again")
        orch.recovery.record_failure(t.id, "timed out")
    with pytest.raises(ValidationFailed, match="limit"):
        orch.recovery.retry_task(t.id, orch.people.operator)
    assert orch.audit.query(action_prefix="recovery.retry_refused")[0].result == "denied"
    assert len(orch.recovery.failures(t.id)) == 4


def test_policy_and_permanent_failures_are_not_retried(orch, proj):
    t = failed_task(orch, proj, error=PermissionDenied("policy said no"))
    with pytest.raises(ValidationFailed, match="policy"):
        orch.recovery.retry_task(t.id, orch.people.operator)
    assert orch.tasks.get_task(t.id).status == S.FAILED


def test_non_idempotent_failures_need_verification_before_retry(orch, proj):
    t = failed_task(orch, proj, idempotent=False)
    with pytest.raises(ValidationFailed, match="idempotent"):
        orch.recovery.retry_task(t.id, orch.people.operator)
    assert orch.recovery.retry_task(t.id, orch.people.operator, confirm_not_executed=True)["attempt"] == 1


def test_only_humans_retry_and_only_failed_tasks(orch, proj):
    t = failed_task(orch, proj)
    for who in (orch.agent_principal("game_designer"), orch.people.viewer, "Vidhya"):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            orch.recovery.retry_task(t.id, who)
    orch.recovery.retry_task(t.id, orch.people.operator)
    with pytest.raises(ValidationFailed, match="only a failed"):
        orch.recovery.retry_task(t.id, orch.people.operator)


def test_scheduler_failures_feed_the_failure_record(orch):
    p = orch.tasks.create_project("Sched fail")
    t = orch.tasks.create_task(p.id, "T", acceptance_criteria=["x"], assignee_agent_id="game_designer")
    orch.tasks.submit(t.id)
    orch.tasks.refresh(p.id)
    r = orch.scheduler.run(p.id, orch.people.operator, provider="external_api")   # disabled provider -> failed execution
    assert r["results"][0]["status"] == "failed"
    assert [f["classification"] for f in orch.recovery.failures(t.id)] == ["policy"]      # refused by the central provider policy


def test_stalled_detection_checkpoints_cancellation_and_report(orch, proj):
    from datetime import datetime, timedelta, timezone
    t = orch.tasks.create_task(proj.id, "Stuck", acceptance_criteria=["x"], assignee_agent_id="game_designer")
    orch.tasks.submit(t.id)
    orch.tasks.refresh(proj.id)
    orch.tasks.transition(t.id, S.IN_PROGRESS, orch.people.operator)
    assert orch.recovery.stalled_tasks(proj.id, minutes=60) == []
    later = datetime.now(timezone.utc) + timedelta(hours=3)
    assert [x["task_id"] for x in orch.recovery.stalled_tasks(proj.id, minutes=60, now=later)] == [t.id]
    cid = orch.recovery.checkpoint(proj.id, "before-risky-step", {"step": 2}, t.id)
    assert orch.recovery.checkpoints(proj.id)[0]["id"] == cid
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        orch.conn.execute("UPDATE checkpoints SET label='x'")
    with pytest.raises(ValidationFailed):
        orch.recovery.cancel_task(t.id, orch.people.operator, " ")
    assert orch.recovery.cancel_task(t.id, orch.people.operator, "no longer needed").status == S.CANCELLED
    assert orch.recovery.failure_report(proj.id)["retry_limit"] == 3


# ------------------------------------------------------- pipeline and Director
def test_pipeline_a_to_j_is_configurable_and_valid(orch):
    wf = orch.workflow_registry.get("RPG_STUDIO_PIPELINE")
    assert len(wf.stages) == 35 and {s.id[0] for s in wf.stages} == set("abcdefghij")
    assert {s.agent for s in wf.stages} == {r.id for r in orch.agents.list_records()} and len(orch.agents.list_records()) == 14
    full = orch.director.plan_objective(orch.tasks.create_project("Full").id, "studio pipeline", "RPG_STUDIO_PIPELINE")
    lean = orch.director.plan_objective(orch.tasks.create_project("Lean").id, "studio pipeline", "RPG_STUDIO_PIPELINE",
                                        {"has_narrative": False, "has_audio": False})
    assert len([t for t in full.tasks if not t.skipped]) == 35
    skipped = {t.stage_id for t in lean.tasks if t.skipped}
    assert {"d_story", "d_world", "d_quests", "d_consistency", "f_audio_reqs", "g_audio"} == skipped
    assert lean.estimated_hours == 4.0 * 29


def test_director_plan_context_cost_and_collaboration_map(orch, proj):
    plan = orch.director.plan_objective(proj.id, "Build the studio pipeline for an RPG", None, {"hourly_rate": 50})
    assert plan.workflow_id == "RPG_STUDIO_PIPELINE" and plan.planner.startswith("rule-based")
    assert plan.proposed_cost == round(plan.estimated_hours * 50, 2)
    assert any("not committed" in r for r in plan.recommendations)
    collab = orch.director.collaboration_map(plan)
    assert collab["c_gdd"]["agent"] == "game_designer" and collab["c_gdd"]["receives_from"] == ["creative_director"]
    assert "Design pillars" in collab["c_gdd"]["handoff_deliverables"]
    assert set(collab["e_architecture"]["receives_from"]) == {"game_designer"}
    assert plan.approvals_required == ["stage 'j_rc_review' needs an approved external_publish"]


def test_end_to_end_pipeline_run_with_deterministic_provider_and_human_gates(orch):
    p = orch.tasks.create_project("E2E RPG")
    plan = orch.director.plan_objective(p.id, "studio pipeline", "RPG_STUDIO_PIPELINE",
                                        {"has_narrative": False, "has_audio": False})
    assert not plan.blockers
    run = orch.director.instantiate(plan, orch.people.operator, mode="manual_execution")
    orch.director.prepare_approval_requests(run.id)
    pending = orch.approvals.pending()
    assert len(pending) == 1 and pending[0].category == ActionCategory.EXTERNAL_PUBLISH      # filed, NOT decided
    res = orch.scheduler.run(p.id, orch.people.operator, provider="deterministic", limit=5)
    assert res["results"] and all("execution_id" in r for r in res["results"])
    first = orch.tasks.get_task(res["results"][0]["task_id"])
    assert first.status == S.REVIEW                       # output awaits a human; nothing completed itself
    assert orch.tasks.list_tasks(project_id=p.id, status=S.COMPLETED) == []
    rep = orch.director.studio_report(p.id)
    assert rep["tasks_by_status"].get("review", 0) >= 1 and "quality_gates" in rep
    assert any(e["type"] == "review" for e in rep["escalations"])


def test_project_context_uses_only_this_projects_reviewed_memory(orch, proj):
    other = orch.tasks.create_project("Other")
    from studioos.core.models import MemoryScope
    a = orch.memory.create(MemoryScope.PROJECT, "game_design", "pillar-a", "cozy", principal=orch.people.approver,
                           project_id=proj.id, title="Pillar A")
    b = orch.memory.create(MemoryScope.PROJECT, "game_design", "secret-b", "other game", principal=orch.people.approver,
                           project_id=other.id, title="Secret B")
    orch.memory.create(MemoryScope.PROJECT, "game_design", "guess", "agent guess", principal=orch.agent_principal("game_designer"),
                       project_id=proj.id, title="Agent guess")                  # unreviewed agent text is NOT context
    assert orch.memory.get(a.id).verification_status.value == "human_reviewed"
    assert orch.director.project_context(proj.id) == ["Pillar A"]
    assert orch.director.plan_objective(proj.id, "plan an rpg").context_refs == ["Pillar A"]


def test_multi_project_isolation_across_every_production_surface(orch):
    a, b = orch.tasks.create_project("Game A"), orch.tasks.create_project("Game B")
    da = draft(orch, a, title="A-GDD", content="g" * 400)
    approve(orch, da)
    orch.quality.evaluate(a.id, "design_completeness", orch.people.operator)
    orch.releases.create(a.id, "1.0.0", orch.people.operator)
    orch.projects.add_milestone(a.id, "A-only", orch.people.operator)
    assert orch.deliverables.list(b.id) == [] and orch.releases.list(b.id) == []
    assert orch.projects.milestones(b.id) == []
    assert orch.quality.get(b.id, "design_completeness").status == "pending"
    assert orch.unity_registry.find(b.id) is None and orch.unity_registry.assets(b.id) == []
    assert orch.recovery.checkpoints(b.id) == []
    assert {e.project_id for e in orch.audit.query(action_prefix="deliverable.")} == {a.id}
