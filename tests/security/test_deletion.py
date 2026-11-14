"""Governed deletion: projects, tasks, release plans, milestones and the owner-only workspace reset.

Covers authorized and unauthorized deletion, forged / cross-project ids, dependency and active-work blockers, shared-file protection,
rollback after a failure, audit records, preview purity, and reset + backup restoration. All on disposable databases."""
import sqlite3

import pytest

from studioos.core.exceptions import ConflictError, NotFoundError, PermissionDenied, ValidationFailed
from studioos.core.models import TaskStatus
from studioos.studio.deletion import CONFIRM_RESET

REASON = "cleanup of a test project"


def mk(o, name="Alpha", who=None):
    who = who or o.people.operator
    return o.projects.create_project(name, "desc", who)


def snapshot(o):
    """Row counts of every table: proves that previews and refusals change nothing."""
    names = [r[0] for r in o.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                                          "AND name NOT LIKE 'memory_fts%' AND name<>'audit_checkpoints' ORDER BY 1")]
    return {n: o.conn.execute(f"SELECT COUNT(*) FROM {n}").fetchone()[0] for n in names if n != "audit_log"}


def delete(o, p, who=None, **kw):
    kw.setdefault("confirm_name", p.name)
    kw.setdefault("reason", REASON)
    return o.deletion.delete_project(p.id, who or o.people.operator, **kw)


# ------------------------------------------------------------------------------------------------------ authorized deletion
def test_project_owner_deletes_a_project_everything_disappears_and_it_is_audited(orch):
    op = orch.people.operator
    p = mk(orch)
    t1 = orch.tasks.create_task(p.id, "Secret task title", actor=op)
    orch.tasks.create_task(p.id, "Another", actor=op)
    orch.projects.add_milestone(p.id, "M1", op)
    res = delete(orch, p)
    assert res["outcome"] in ("removed", "retained_as_tombstone") and res["removed"]["tasks"] == 2
    assert [x.id for x in orch.tasks.list_projects()] == []
    with pytest.raises(NotFoundError):
        orch.tasks.get_project(p.id)
    with pytest.raises(NotFoundError):
        orch.tasks.get_task(t1.id, op)
    assert orch.tasks.list_tasks(project_id=None, principal=op) == []
    assert p.id not in orch.insights.visible_project_ids(op)
    row = orch.conn.execute("SELECT * FROM projects WHERE id=?", (p.id,)).fetchone()
    if row:                                                        # tombstone: scrubbed and hidden
        assert row["name"] == f"[deleted project #{p.id}]" and row["description"] == "" and row["deleted_by"] == op.id
    assert orch.conn.execute("SELECT COUNT(*) FROM project_milestones WHERE project_id=?", (p.id,)).fetchone()[0] == 0
    assert orch.conn.execute("SELECT COUNT(*) FROM project_members WHERE project_id=?", (p.id,)).fetchone()[0] == 0
    e = orch.audit.query(action_prefix="project.deleted")[0]
    assert e.actor == op.id or e.actor == "Oscar Operator"
    assert e.details["reason"] == REASON and e.details["name"] == "Alpha" and e.project_id == p.id
    assert orch.audit.verify_chain()["ok"]


def test_project_admin_member_may_delete_and_a_name_can_be_reused(orch):
    p = mk(orch)
    orch.access.add_member(p.id, "Alice Approver", "admin", orch.people.operator)
    delete(orch, p, who=orch.people.approver)
    assert mk(orch).name == "Alpha"                                # the tombstone does not hold the name


def test_task_delete_removes_a_plain_task_and_tombstones_one_with_history(orch):
    op = orch.people.operator
    p = mk(orch)
    plain = orch.tasks.create_task(p.id, "plain", actor=op)
    with_comment = orch.tasks.create_task(p.id, "has a comment", actor=op)
    orch.tasks.add_comment(with_comment.id, "an append-only comment", op)
    assert orch.deletion.delete_task(plain.id, op, confirm=True, reason=REASON)["outcome"] == "removed"
    assert orch.conn.execute("SELECT COUNT(*) FROM tasks WHERE id=?", (plain.id,)).fetchone()[0] == 0
    assert orch.deletion.delete_task(with_comment.id, op, confirm=True, reason=REASON)["outcome"] == "retained_as_tombstone"
    r = orch.conn.execute("SELECT title, description, deleted_by FROM tasks WHERE id=?", (with_comment.id,)).fetchone()
    assert r["title"] == f"[deleted task #{with_comment.id}]" and r["deleted_by"] == op.id
    assert orch.conn.execute("SELECT COUNT(*) FROM task_comments WHERE task_id=?", (with_comment.id,)).fetchone()[0] == 1
    assert orch.tasks.list_tasks(project_id=p.id, principal=op) == []
    acts = [e for e in orch.audit.query(action_prefix="task.deleted")]
    assert len(acts) == 2 and {e.details["outcome"] for e in acts} == {"removed", "retained_as_tombstone"}
    assert all(e.details["reason"] == REASON for e in acts)


def test_release_plan_and_milestone_deletion(orch):
    op = orch.people.operator
    p = mk(orch)
    plan = orch.releases.create(p.id, "0.1.0", op)
    ms = orch.projects.add_milestone(p.id, "Alpha milestone", op)
    with pytest.raises(ValidationFailed):
        orch.deletion.delete_release_plan(plan.id, op, confirm=False, reason=REASON)
    orch.deletion.delete_release_plan(plan.id, op, confirm=True, reason=REASON)
    orch.deletion.delete_milestone(ms.id, op, confirm=True, reason=REASON)
    assert orch.releases.list(p.id) == [] and orch.projects.milestones(p.id) == []
    assert {e.action for e in orch.audit.query(category="deletion")} >= {"release_plan.deleted", "milestone.deleted"}


def test_a_plan_that_has_been_acted_on_is_never_deleted(orch):
    op = orch.people.operator
    p = mk(orch)
    plan = orch.releases.create(p.id, "0.2.0", op)
    orch.conn.execute("UPDATE release_plans SET status='candidate' WHERE id=?", (plan.id,))
    with pytest.raises(ConflictError):
        orch.deletion.delete_release_plan(plan.id, op, confirm=True, reason=REASON)
    assert orch.releases.get(plan.id).status == "candidate"


# --------------------------------------------------------------------------------------------------- unauthorized deletion
def test_nobody_without_project_admin_can_delete_a_project(orch):
    P = orch.people
    p = mk(orch)
    orch.access.add_member(p.id, "Vera Viewer", "viewer", P.operator)
    orch.access.add_member(p.id, "Alice Approver", "operator", P.operator)
    before = snapshot(orch)
    attempts = {"viewer member": P.viewer, "operator member": P.approver, "studio owner who is not a member": P.owner,
                "anonymous": None, "agent": orch.agent_principal("game_designer"), "scheduler": orch.identity.issue_system("scheduler"),
                "a plain string": "Oscar Operator"}
    for who, principal in attempts.items():
        with pytest.raises((PermissionDenied, Exception)) as ei:
            orch.deletion.delete_project(p.id, principal, confirm_name="Alpha", reason=REASON)
        assert not isinstance(ei.value, (ValidationFailed, ConflictError, NotFoundError)), who
    assert snapshot(orch) == before and orch.tasks.get_project(p.id).name == "Alpha"
    assert any(e.result == "denied" for e in orch.audit.query(action_prefix="policy.project.delete"))


def test_the_inventory_needs_the_same_authority_as_the_deletion(orch):
    P = orch.people
    p = mk(orch)
    for who in (P.viewer, P.owner, None):
        with pytest.raises(PermissionDenied):
            orch.deletion.project_inventory(p.id, who)
    assert orch.deletion.project_inventory(p.id, P.operator)["project"]["name"] == "Alpha"


def test_task_delete_needs_operate_and_refuses_viewers_agents_and_anonymous(orch):
    P = orch.people
    p = mk(orch)
    orch.access.add_member(p.id, "Vera Viewer", "viewer", P.operator)
    t = orch.tasks.create_task(p.id, "keep me", actor=P.operator)
    for who in (P.viewer, P.approver, None, orch.agent_principal("game_designer"), orch.identity.issue_system("scheduler")):
        with pytest.raises(PermissionDenied):
            orch.deletion.delete_task(t.id, who, confirm=True, reason=REASON)
    assert orch.tasks.get_task(t.id, P.operator).title == "keep me"


def test_wrong_confirmation_or_missing_reason_changes_nothing_and_is_audited(orch):
    p = mk(orch)
    orch.tasks.create_task(p.id, "x", actor=orch.people.operator)
    before = snapshot(orch)
    for name in ("alpha", "Alpha ", "", "Alph", None, "Alpha; DROP TABLE projects"):
        with pytest.raises(ValidationFailed):
            orch.deletion.delete_project(p.id, orch.people.operator, confirm_name=name, reason=REASON)
    for reason in ("", "  ", "no", None, "x" * 501):
        with pytest.raises(ValidationFailed):
            orch.deletion.delete_project(p.id, orch.people.operator, confirm_name="Alpha", reason=reason)
    with pytest.raises(ValidationFailed):
        orch.deletion.delete_task(1, orch.people.operator, confirm=False, reason=REASON)
    assert snapshot(orch) == before
    assert len(orch.audit.query(action_prefix="project.delete_refused")) >= 6


def test_forged_and_missing_ids_are_refused(orch):
    P = orch.people
    for bad in (0, -1, 9999):
        with pytest.raises(NotFoundError):
            orch.deletion.delete_project(bad, P.operator, confirm_name="x", reason=REASON)
        with pytest.raises(NotFoundError):
            orch.deletion.delete_task(bad, P.operator, confirm=True, reason=REASON)
    with pytest.raises((ValidationFailed, NotFoundError, TypeError, sqlite3.Error)):
        orch.deletion.delete_task("1 OR 1=1", P.operator, confirm=True, reason=REASON)


def test_a_legacy_open_project_also_needs_the_studio_owner(orch):
    """Membership gives no protection on an open project, so deletion there needs the governance permission."""
    P = orch.people
    p = mk(orch)
    orch.access.set_access_mode(p.id, "open", P.owner)
    for who in (P.operator, P.approver, P.viewer, None):
        with pytest.raises(PermissionDenied):
            orch.deletion.delete_project(p.id, who, confirm_name="Alpha", reason=REASON)
    assert delete(orch, p, who=P.owner)["project_id"] == p.id


# ---------------------------------------------------------------------------------------------- cross-project protection
def test_deleting_one_project_leaves_every_other_project_untouched(orch):
    op = orch.people.operator
    a, b = mk(orch, "Alpha"), mk(orch, "Beta")
    ta = orch.tasks.create_task(a.id, "a1", actor=op)
    tb1 = orch.tasks.create_task(b.id, "b1", actor=op)
    tb2 = orch.tasks.create_task(b.id, "b2", actor=op)
    orch.tasks.add_dependency(tb2.id, tb1.id, op)
    orch.tasks.add_comment(tb1.id, "keep", op)
    orch.projects.add_milestone(b.id, "BM", op)
    orch.access.add_member(b.id, "Vera Viewer", "viewer", op)
    before_b = {t: orch.conn.execute(f"SELECT COUNT(*) FROM {t} WHERE project_id=?", (b.id,)).fetchone()[0]
                for t in ("tasks", "project_members", "project_milestones", "project_member_events")}
    delete(orch, a)
    after_b = {t: orch.conn.execute(f"SELECT COUNT(*) FROM {t} WHERE project_id=?", (b.id,)).fetchone()[0] for t in before_b}
    assert after_b == before_b
    assert orch.conn.execute("SELECT COUNT(*) FROM task_dependencies").fetchone()[0] == 1
    assert [t.title for t in orch.tasks.list_tasks(project_id=b.id, principal=op)] == ["b1", "b2"]
    assert orch.conn.execute("SELECT COUNT(*) FROM tasks WHERE id=? AND deleted_at IS NULL", (ta.id,)).fetchone()[0] == 0


def test_authority_in_one_project_never_reaches_a_task_of_another(orch):
    P = orch.people
    a, b = mk(orch, "Alpha"), mk(orch, "Beta", P.approver)         # the operator owns Alpha only
    tb = orch.tasks.create_task(b.id, "beta task", actor=P.approver)
    with pytest.raises(PermissionDenied):
        orch.deletion.delete_task(tb.id, P.operator, confirm=True, reason=REASON)
    with pytest.raises(PermissionDenied):
        orch.deletion.delete_project(b.id, P.operator, confirm_name="Beta", reason=REASON)
    assert orch.tasks.get_task(tb.id, P.approver).title == "beta task" and orch.tasks.get_project(a.id).name == "Alpha"


def test_shared_file_registrations_of_other_projects_and_files_on_disk_survive(orch, sandbox):
    op = orch.people.operator
    a, b = mk(orch, "Alpha"), mk(orch, "Beta")
    shared = sandbox.imports / "shared_texture.png"
    shared.write_bytes(b"not really a png")
    for pid in (a.id, b.id):
        orch.conn.execute("INSERT INTO project_assets (project_id,name,asset_type,location,created_by,created_at,updated_at) "
                          "VALUES (?,?,?,?,?,?,?)", (pid, "tex", "texture", str(shared), "t", "2026-01-01", "2026-01-01"))
    inv = orch.deletion.project_inventory(a.id, op)
    assert [s["path"] for s in inv["shared_paths"]] == [str(shared)] and "No file on disk is touched" in inv["files"]
    delete(orch, a)
    assert shared.read_bytes() == b"not really a png"
    assert orch.conn.execute("SELECT COUNT(*) FROM project_assets WHERE project_id=?", (b.id,)).fetchone()[0] == 1
    assert orch.conn.execute("SELECT COUNT(*) FROM project_assets WHERE project_id=?", (a.id,)).fetchone()[0] == 0


# ------------------------------------------------------------------------------------------------------ dependency blockers
def test_active_work_blocks_project_deletion_and_nothing_changes(orch):
    op = orch.people.operator
    p = mk(orch)
    run = orch.workflows.initialize("GAME_PRODUCTION", p.id, op, "planning_only")
    orch.workflows.start(run.id, op)
    before = snapshot(orch)
    with pytest.raises(ConflictError, match="active workflow"):
        delete(orch, p)
    assert snapshot(orch) == before
    assert orch.audit.query(action_prefix="project.delete_refused")[0].result == "denied"
    orch.workflows.cancel(run.id, op)
    delete(orch, p)


def test_task_blockers_in_progress_dependents_and_active_workflow_stages(orch):
    op = orch.people.operator
    p = mk(orch)
    base = orch.tasks.create_task(p.id, "base", actor=op)
    dep = orch.tasks.create_task(p.id, "dependent", actor=op)
    orch.tasks.add_dependency(dep.id, base.id, op)
    with pytest.raises(ConflictError, match="depend on it"):
        orch.deletion.delete_task(base.id, op, confirm=True, reason=REASON)
    orch.tasks.remove_dependency(dep.id, base.id, op)
    orch.conn.execute("UPDATE tasks SET status='in_progress' WHERE id=?", (dep.id,))
    with pytest.raises(ConflictError, match="in progress"):
        orch.deletion.delete_task(dep.id, op, confirm=True, reason=REASON)
    run = orch.workflows.initialize("GAME_PRODUCTION", p.id, op, "planning_only")
    staged = orch.conn.execute("SELECT task_id FROM workflow_run_stages WHERE run_id=? LIMIT 1", (run.id,)).fetchone()[0]
    with pytest.raises(ConflictError, match="active workflow"):
        orch.deletion.delete_task(staged, op, confirm=True, reason=REASON)
    assert orch.deletion.task_inventory(base.id, op)["blockers"] == []
    orch.deletion.delete_task(base.id, op, confirm=True, reason=REASON)


def test_pending_execution_blocks_deletion(orch):
    op = orch.people.operator
    p = mk(orch)
    t = orch.tasks.create_task(p.id, "needs run", actor=op)
    orch.tasks.assign(t.id, "game_designer", op)
    orch.conn.execute(                        # a scheduled execution (arranged directly on the disposable database)
        "INSERT INTO executions (task_id,project_id,agent_id,provider,model,prompt,prompt_version,context,scheduled_by,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)", (t.id, p.id, "game_designer", "deterministic", "m", "p", "1", "{}", "t", "2026-01-01"))
    with pytest.raises(ConflictError, match="execution"):
        orch.deletion.delete_task(t.id, op, confirm=True, reason=REASON)
    with pytest.raises(ConflictError, match="execution"):
        delete(orch, p)


def test_append_only_history_survives_and_stays_hidden(orch):
    op = orch.people.operator
    p = mk(orch)
    t = orch.tasks.create_task(p.id, "audited work", actor=op)
    orch.tasks.add_comment(t.id, "history", op)
    res = delete(orch, p)
    assert res["retained"].get("tasks (tombstoned)") == 1
    assert orch.conn.execute("SELECT COUNT(*) FROM task_comments WHERE task_id=?", (t.id,)).fetchone()[0] == 1
    assert orch.conn.execute("SELECT COUNT(*) FROM audit_log WHERE project_id=?", (p.id,)).fetchone()[0] >= 1
    assert orch.conn.execute("SELECT COUNT(*) FROM project_member_events WHERE project_id=?", (p.id,)).fetchone()[0] >= 1
    assert orch.conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_deleted_project_cannot_get_members_or_new_tasks_back(orch):
    P = orch.people
    p = mk(orch)
    delete(orch, p)
    with pytest.raises(NotFoundError):
        orch.access.add_member(p.id, "Vera Viewer", "viewer", P.owner)
    with pytest.raises(NotFoundError):
        orch.tasks.create_task(p.id, "ghost", actor=P.operator)
    with pytest.raises(NotFoundError):
        delete(orch, p)                                            # and it cannot be deleted twice


# ------------------------------------------------------------------------------------------------- transactions / rollback
def test_a_failure_in_the_middle_rolls_everything_back(orch, monkeypatch):
    op = orch.people.operator
    p = mk(orch)
    for i in range(3):
        orch.tasks.create_task(p.id, f"t{i}", actor=op)
    orch.projects.add_milestone(p.id, "M", op)
    before = snapshot(orch)
    calls = {"n": 0}
    real = orch.deletion._purge_task

    def flaky(task_id, who_id):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("disk full (injected)")
        return real(task_id, who_id)

    monkeypatch.setattr(orch.deletion, "_purge_task", flaky)
    with pytest.raises(RuntimeError):
        delete(orch, p)
    assert snapshot(orch) == before and orch.tasks.get_project(p.id).name == "Alpha"
    assert len(orch.tasks.list_tasks(project_id=p.id, principal=op)) == 3
    assert not orch.audit.query(action_prefix="project.deleted")


def test_a_failure_to_write_the_audit_entry_rolls_the_deletion_back(orch, monkeypatch):
    op = orch.people.operator
    p = mk(orch)
    t = orch.tasks.create_task(p.id, "stay", actor=op)
    before = snapshot(orch)

    def boom(*a, **k):
        raise RuntimeError("audit unavailable (injected)")

    monkeypatch.setattr(orch.deletion, "_log", boom)
    with pytest.raises(RuntimeError):
        orch.deletion.delete_task(t.id, op, confirm=True, reason=REASON)
    with pytest.raises(RuntimeError):
        delete(orch, p)
    assert snapshot(orch) == before


def test_previews_change_nothing(orch):
    op = orch.people.operator
    p = mk(orch)
    t = orch.tasks.create_task(p.id, "x", actor=op)
    orch.tasks.add_comment(t.id, "c", op)
    before = snapshot(orch)
    inv = orch.deletion.project_inventory(p.id, op)
    orch.deletion.task_inventory(t.id, op)
    orch.deletion.reset_inventory(orch.people.owner)
    assert snapshot(orch) == before and inv["will_remove"].get("tasks", 0) == 0 and inv["will_retain"]["tasks (tombstoned)"] == 1
    assert orch.tasks.get_task(t.id, op).title == "x"


def test_deletion_audit_is_visible_to_the_studio_owner_only(orch):
    P = orch.people
    p = mk(orch)
    delete(orch, p)
    owner_view = [e.action for e in orch.insights.audit_events(P.owner, limit=200)]
    viewer_view = [e.action for e in orch.insights.audit_events(P.viewer, limit=200)]
    assert "project.deleted" in owner_view and "project.deleted" not in viewer_view
    assert "project.deleted" not in [e.action for e in orch.insights.audit_events(None)]


# ----------------------------------------------------------------------------------------------------- workspace reset
def test_only_the_studio_owner_can_reset_or_even_inventory(orch):
    P = orch.people
    mk(orch)
    before = snapshot(orch)
    for who in (P.operator, P.approver, P.viewer, None, orch.agent_principal("game_designer"), orch.identity.issue_system("backup")):
        with pytest.raises(PermissionDenied):
            orch.deletion.reset_inventory(who)
        with pytest.raises(PermissionDenied):
            orch.deletion.reset_workspace(who, confirm_phrase=CONFIRM_RESET, expected_projects=1, reason=REASON)
    assert snapshot(orch) == before


def test_reset_confirmation_staleness_and_blockers_are_enforced(orch):
    P = orch.people
    p = mk(orch)
    for phrase in ("", "reset workspace", "RESET", None):
        with pytest.raises(ValidationFailed):
            orch.deletion.reset_workspace(P.owner, confirm_phrase=phrase, expected_projects=1, reason=REASON)
    with pytest.raises(ConflictError, match="changed since the inventory"):
        orch.deletion.reset_workspace(P.owner, confirm_phrase=CONFIRM_RESET, expected_projects=5, reason=REASON)
    run = orch.workflows.initialize("GAME_PRODUCTION", p.id, P.operator, "planning_only")
    orch.workflows.start(run.id, P.operator)
    before = snapshot(orch)
    with pytest.raises(ConflictError, match="active workflow"):
        orch.deletion.reset_workspace(P.owner, confirm_phrase=CONFIRM_RESET, expected_projects=1, reason=REASON)
    assert snapshot(orch) == before and orch.tasks.get_project(p.id).name == "Alpha"
    assert not orch.backups.list(P.owner)                            # nothing was backed up either: it refused first


def test_reset_without_a_verified_backup_changes_nothing(orch, monkeypatch):
    P = orch.people
    mk(orch)
    before = snapshot(orch)

    def broken(*a, **k):
        raise RuntimeError("backup volume offline (injected)")

    monkeypatch.setattr(orch.backups, "create", broken)
    with pytest.raises(ConflictError, match="backup could not be created and verified"):
        orch.deletion.reset_workspace(P.owner, confirm_phrase=CONFIRM_RESET, expected_projects=1, reason=REASON)
    assert snapshot(orch) == before and len(orch.tasks.list_projects()) == 1


def test_a_failed_final_verification_rolls_the_whole_reset_back(orch, monkeypatch):
    P = orch.people
    p = mk(orch)
    orch.tasks.create_task(p.id, "stay", actor=P.operator)
    before = snapshot(orch)
    monkeypatch.setattr(orch.deletion, "_verify_final_state", lambda b: (_ for _ in ()).throw(ConflictError("verification failed (injected)")))
    with pytest.raises(ConflictError, match="verification failed"):
        orch.deletion.reset_workspace(P.owner, confirm_phrase=CONFIRM_RESET, expected_projects=1, reason=REASON)
    assert snapshot(orch) == before and len(orch.tasks.list_tasks(project_id=p.id, principal=P.operator)) == 1


def test_reset_clears_projects_preserves_everything_else_and_the_backup_restores(orch, tmp_path):
    P = orch.people
    a, b = mk(orch, "Alpha"), mk(orch, "Beta", P.approver)
    orch.tasks.create_task(a.id, "a1", actor=P.operator)
    orch.tasks.add_comment(orch.tasks.create_task(b.id, "b1", actor=P.approver).id, "history", P.approver)
    shared = tmp_path / "keep_me.txt"
    shared.write_text("unrelated file")
    inv = orch.deletion.reset_inventory(P.owner)
    assert inv["project_count"] == 2 and {x["name"] for x in inv["projects"]} == {"Alpha", "Beta"} and not inv["blockers"]
    preserved_before = inv["preserved"]
    res = orch.deletion.reset_workspace(P.owner, confirm_phrase=CONFIRM_RESET, expected_projects=2, reason="start fresh")
    assert res["projects"] == 2 and res["audit_chain_ok"] and res["preserved"] == preserved_before
    assert orch.tasks.list_projects() == [] and orch.insights.visible_project_ids(P.operator) == set()
    assert orch.conn.execute("SELECT COUNT(*) FROM tasks WHERE deleted_at IS NULL").fetchone()[0] == 0
    # users, sessions, agents, definitions and the schema are untouched; the owner can still act
    assert orch.deletion._preserved() == preserved_before
    assert orch.identity.verify(P.owner).id == P.owner.id
    assert orch.audit.query(action_prefix="workspace.reset")[0].details["backup_id"] == res["backup_id"]
    assert len(orch.audit.query(action_prefix="project.deleted")) == 2 and orch.audit.verify_chain()["ok"]
    assert shared.read_text() == "unrelated file"
    # the new workspace works, and the old names can be reused
    assert mk(orch, "Alpha").name == "Alpha"
    # the pre-reset backup verifies and restores to a NEW file that still holds both projects
    assert orch.backups.verify(res["backup_id"], P.owner)["ok"]
    restored = orch.backups.restore(res["backup_id"], P.owner, confirm=True)
    c = sqlite3.connect(restored["restored_to"])
    try:
        assert sorted(r[0] for r in c.execute("SELECT name FROM projects WHERE deleted_at IS NULL")) == ["Alpha", "Beta"]
        assert c.execute("SELECT COUNT(*) FROM tasks WHERE deleted_at IS NULL").fetchone()[0] == 2
    finally:
        c.close()


def test_reset_with_no_projects_still_backs_up_and_succeeds(orch):
    res = orch.deletion.reset_workspace(orch.people.owner, confirm_phrase=CONFIRM_RESET, expected_projects=0, reason=REASON)
    assert res["projects"] == 0 and res["backup_id"]


def test_demo_data_can_be_reset_and_reloaded(orch):
    P = orch.people
    demo = orch.seed_demo(P.owner)
    with pytest.raises(ConflictError, match="active workflow"):               # the demo's run is running: stop it first
        orch.deletion.reset_workspace(P.owner, confirm_phrase=CONFIRM_RESET, expected_projects=1, reason=REASON)
    run_id = orch.conn.execute("SELECT id FROM workflow_runs WHERE project_id=?", (demo.id,)).fetchone()[0]
    orch.workflows.cancel(run_id, P.owner)
    n = orch.deletion.reset_inventory(P.owner)["project_count"]
    assert n == 1
    orch.deletion.reset_workspace(P.owner, confirm_phrase=CONFIRM_RESET, expected_projects=1, reason=REASON)
    assert demo.id not in {p.id for p in orch.tasks.list_projects()}
    assert orch.seed_demo(P.owner).id != demo.id
