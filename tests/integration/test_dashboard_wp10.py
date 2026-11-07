"""WP10: the completed dashboard. A role matrix over EVERY page (owner/studio admin, project owner-operator, reviewer, viewer, signed out),
visibility of the new controls per role, the new controls end to end, and hostile text. Roles are real verified principals."""
import re
import sys

import pytest

from tests.integration.test_dashboard import PAGES, db, make

SEED = "from tests.integration.wp10_seed import with_everything\nwith_everything(o)"
ROLES = ["owner", "operator", "approver", "viewer", ""]               # "" = signed out
MUTATING_LABELS = ["Store as a draft plan", "Set limit", "Reserve", "Record outcome", "Record a checkpoint",
                   "Create an encrypted backup now", "Persist the current definitions (governance)"]
needs_dpapi = pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI backups")


def inert(value) -> str:
    """Markdown text with its backslash escapes removed: what remains must contain no live HTML or link syntax."""
    return re.sub(r"[\\](.)", "", str(value).lower())


def labels(at):
    return {b.label for b in at.button}


@pytest.mark.parametrize("role", ROLES)
def test_every_page_renders_for_every_role_with_data(tmp_path, role):
    for page in PAGES:
        at = make(tmp_path, page, actor=role, seed=SEED).run()
        assert not at.exception, f"{page} as {role or 'signed-out'}: {at.exception}"
        for m in list(at.markdown) + list(at.caption):               # st.text is literal plain text and inert by construction
            assert "<script" not in inert(m.value), f"{page}: raw script text rendered"


@pytest.mark.parametrize("role", ["viewer", ""])
def test_read_only_roles_see_none_of_the_new_mutating_controls(tmp_path, role):
    for page in ("studio_control", "workflows", "budget", "settings", "agents"):
        at = make(tmp_path, page, actor=role, seed=SEED).run()
        assert not at.exception
        assert not (labels(at) & set(MUTATING_LABELS)), f"{page} as {role or 'signed-out'} shows {labels(at) & set(MUTATING_LABELS)}"
    at = make(tmp_path, "studio_control", actor=role, seed=SEED).run()
    assert not [b for b in at.button if b.key and b.key.startswith("dp_") and b.key != "dp_analyse"]       # (analyse is read-only)


def test_operators_see_the_controls_and_viewers_get_a_plain_denial_instead_of_a_crash(tmp_path):
    op = make(tmp_path, "budget", actor="operator", seed=SEED).run()
    assert {"Set limit", "Reserve"} <= labels(op)
    wf = make(tmp_path, "workflows", actor="operator", seed=SEED).run()
    assert "Record outcome" in labels(wf) and "Record a checkpoint" in labels(wf)
    sc = make(tmp_path, "studio_control", actor="operator", seed=SEED).run()
    assert "Store as a draft plan" in labels(sc)
    viewer = make(tmp_path, "studio_control", actor="viewer", seed=SEED).run()
    assert not viewer.exception and any("Stored plans" in s.value for s in viewer.subheader)          # plans are readable, not editable


def test_a_plan_goes_draft_approved_run_through_three_different_roles_and_hostile_text_stays_inert(tmp_path):
    seed = "from tests.integration.wp10_seed import matrix_project\nmatrix_project(o)"
    op = make(tmp_path, "studio_control", actor="operator", seed=seed).run()
    op.text_input(key="dp_title").set_value("<script>alert(1)</script> Level one")                    # form widgets: no rerun in between
    op.text_area(key="dp_desc").set_value("![x](http://evil.example/p.png) [click](javascript:alert(1)) <img src=x onerror=alert(1)>")
    [b for b in op.button if b.label == "Store as a draft plan"][0].click().run()
    assert not op.exception
    c = db(tmp_path)
    row = c.execute("SELECT id,status,planning_mode,created_by FROM director_plans").fetchone()
    assert tuple(row) == (1, "draft", "rule_based", "Oscar Operator")
    assert c.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 0                         # drafting creates nothing
    for m in list(op.markdown) + list(op.caption):
        v = inert(m.value)
        assert "<script" not in v and "<img" not in v and "](http" not in v
    # an operator cannot approve (no approve_requests): the button reports a denial and nothing changes
    op.button(key="dp_approve").click().run()
    assert not op.exception and c.execute("SELECT status FROM director_plans").fetchone()[0] == "draft"
    approver = make(tmp_path, "studio_control", actor="approver", seed=seed).run()
    approver.button(key="dp_approve").click().run()
    assert not approver.exception and tuple(c.execute("SELECT status, decided_by FROM director_plans").fetchone()) == ("approved", "Alice Approver")
    op2 = make(tmp_path, "studio_control", actor="operator", seed=seed).run()
    op2.button(key="dp_instantiate").click().run()
    assert not op2.exception
    assert tuple(c.execute("SELECT status FROM director_plans").fetchone()) == ("instantiated",)
    assert c.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 1
    c.close()


def test_an_invalid_objective_is_reported_not_stored_and_does_not_crash(tmp_path):
    seed = "from tests.integration.wp10_seed import matrix_project\nmatrix_project(o)"
    op = make(tmp_path, "studio_control", actor="operator", seed=seed).run()
    op.text_input(key="dp_title").set_value("x")                                                     # too short
    [b for b in op.button if b.label == "Store as a draft plan"][0].click().run()
    assert not op.exception and op.error
    assert db(tmp_path).execute("SELECT COUNT(*) FROM director_plans").fetchone()[0] == 0


def test_workflow_outcomes_and_checkpoints_through_the_page(tmp_path):
    op = make(tmp_path, "workflows", actor="operator", seed=SEED).run()
    op.selectbox(key="wo_outcome").select("needs_rework").run()
    op.text_input(key="wo_note").set_value("crash on level 2 <b>bold</b>").run()
    [b for b in op.button if b.label == "Record outcome"][0].click().run()
    assert not op.exception
    c = db(tmp_path)
    assert tuple(c.execute("SELECT stage_id, outcome, action FROM workflow_stage_outcomes").fetchone()) == (
        "quality_assurance", "needs_rework", "rework")
    assert c.execute("SELECT COUNT(*) FROM workflow_run_stages WHERE stage_id LIKE '%#1'").fetchone()[0] == 2
    op.text_input(key="wo_cp_label").set_value("before the review").run()
    [b for b in op.button if b.label == "Record a checkpoint"][0].click().run()
    assert not op.exception and c.execute("SELECT COUNT(*) FROM workflow_events WHERE event='checkpoint'").fetchone()[0] == 2
    viewer = make(tmp_path, "workflows", actor="viewer", seed=SEED).run()
    assert not viewer.exception and "Record outcome" not in labels(viewer)
    c.close()


def test_budget_page_shows_limits_reservations_and_refuses_inexact_amounts(tmp_path):
    op = make(tmp_path, "budget", actor="approver", seed=SEED).run()
    assert not op.exception
    tables = " ".join(str(d.value) for d in op.dataframe)
    assert "asset" in tables and "300" in tables                                                        # the seeded category limit
    op.text_input(key="bc_lamount").set_value("10.005")                                                 # three decimals for USD
    [b for b in op.button if b.label == "Set limit"][0].click().run()
    assert not op.exception and any("decimal" in e.value for e in op.error)
    assert db(tmp_path).execute("SELECT COUNT(*) FROM budget_category_limits").fetchone()[0] == 1       # nothing was stored


@needs_dpapi
def test_backup_management_creates_verifies_and_restores_to_a_new_file_only(tmp_path):
    op = make(tmp_path, "settings", actor="operator", seed=SEED).run()
    [b for b in op.button if b.label == "Create an encrypted backup now"][0].click().run()
    assert not op.exception
    files = sorted((tmp_path / "bk").glob("*.sobak"))
    assert len(files) == 1 and b"SQLite format" not in files[0].read_bytes()
    op2 = make(tmp_path, "settings", actor="operator", seed=SEED).run()
    op2.button(key="bk_verify").click().run()
    assert not op2.exception and any("Verified" in s.value for s in op2.success)
    op2.button(key="bk_restore").click().run()                                                          # operators may not restore
    assert not op2.exception and op2.error and not (tmp_path / "bk" / "restored").exists()
    op2.button(key="bk_prune").click().run()                                                            # nor prune
    assert op2.error and len(list((tmp_path / "bk").glob("*.sobak"))) == 1
    owner = make(tmp_path, "settings", actor="owner", seed=SEED).run()
    owner.button(key="bk_restore").click().run()                                                        # no confirmation ticked
    assert not owner.exception and owner.error and not (tmp_path / "bk" / "restored").exists()
    owner.checkbox(key="bk_confirm").check()
    owner.button(key="bk_restore").click().run()
    assert not owner.exception and len(list((tmp_path / "bk" / "restored").glob("*.db"))) == 1


def test_agent_messages_are_read_only_and_limited_to_projects_the_viewer_can_see(tmp_path):
    seed = ("from tests.integration.wp10_seed import matrix_project\np = matrix_project(o)\nother = o.projects.create_project('Hidden', '', o.people.owner)\n"
            "import json\nfor proj, subj in ((p, 'Visible handoff'), (other, 'Secret handoff')):\n"
            "    o.conn.execute(\"INSERT INTO agent_messages (correlation_id,kind,from_agent,to_agent,project_id,subject,body,created_at) \"\n"
            "                   \"VALUES (?,?,?,?,?,?,?,?)\", ('c'+str(proj.id), 'status', 'qa_engineer', 'game_designer', proj.id, subj, 'body of '+subj, '2026-01-01T00:00:00+00:00'))")
    at = make(tmp_path, "agents", actor="viewer", seed=seed).run()
    at.selectbox(key="ag_sel").select_index(next(i for i, a in enumerate(at.selectbox(key="ag_sel").options) if "game_designer" in a)).run()
    shown = " ".join(str(d.value) for d in at.dataframe)
    assert "Visible handoff" in shown and "Secret handoff" not in shown
    assert not [b for b in at.button if "send" in b.label.lower()]
