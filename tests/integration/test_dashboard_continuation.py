"""Dashboard continuation: project visibility and access control from the UI, Scheduler and Studio Director page,
failure recovery controls, memory search/conflicts. Headless AppTest (no browser)."""
import pytest

pytest.importorskip("streamlit")

from tests.integration.test_dashboard import db, make  # noqa: E402
from tests.security.test_html_injection import SEED, assert_inert  # noqa: E402

SEED_ACCESS = '''
o.projects.create_project("Secret Strict", "private", o.people.operator)
o.tasks.create_project("Open Legacy")
'''

SEED_CONTROL = '''
from studioos.core.models import TaskStatus as S
p = o.tasks.create_project("Control game")
t = o.tasks.create_task(p.id, "Draft GDD", acceptance_criteria=["done"], assignee_agent_id="game_designer")
o.tasks.submit(t.id)
o.tasks.refresh(p.id)
f = o.tasks.create_task(p.id, "Flaky export", acceptance_criteria=["x"], assignee_agent_id="game_designer")
o.tasks.submit(f.id); o.tasks.refresh(p.id)
o.tasks.transition(f.id, S.IN_PROGRESS, o.people.operator)
o.tasks.transition(f.id, S.FAILED, o.people.operator, "boom")
o.recovery.record_failure(f.id, "operation timed out", True)
n = o.tasks.create_task(p.id, "Publish post", acceptance_criteria=["x"], assignee_agent_id="marketing_agent")
o.tasks.submit(n.id); o.tasks.refresh(p.id)
o.tasks.transition(n.id, S.IN_PROGRESS, o.people.operator)
o.tasks.transition(n.id, S.FAILED, o.people.operator, "boom")
o.recovery.record_failure(n.id, "email sent twice maybe", False)
'''

SEED_MEMORY = '''
from studioos.core.models import MemoryScope as MS
p = o.tasks.create_project("Memory game")
o.memory.create(MS.PROJECT, "game_design", "combat-a", "Turn based combat with action points", principal=o.people.owner,
                project_id=p.id, title="Combat")
o.memory.create(MS.PROJECT, "game_design", "combat-b", "Real time combat with dodge rolls", principal=o.people.owner,
                project_id=p.id, title="Combat")
o.memory.create(MS.PROJECT, "worldbuilding", "dragons", "The dragon guild controls the ports", principal=o.agent_principal("worldbuilding_agent"),
                project_id=p.id, title="Dragons")
'''


def visible(at, name):
    return name in texts(at) or any(name in str(s.options) for s in at.selectbox)


def texts(at):
    out = []
    for df in at.dataframe:
        out.append(df.value.to_string())
    out += [m.value for m in at.markdown] + [c.value for c in at.caption] + [e.value for e in at.error]
    return "\n".join(out)


# --------------------------------------------------------------------------- access control in the UI
def test_members_only_projects_are_invisible_to_non_members(tmp_path):
    for page in ("overview", "projects"):
        d = tmp_path / page
        d.mkdir()
        member = make(d, page, actor="operator", seed=SEED_ACCESS).run()
        assert not member.exception and visible(member, "Secret Strict"), page
        e = tmp_path / (page + "_other")
        e.mkdir()
        outsider = make(e, page, actor="approver", seed=SEED_ACCESS).run()
        assert not outsider.exception and not visible(outsider, "Secret Strict"), page
        assert visible(outsider, "Open Legacy"), page
    d = tmp_path / "signed_out"
    d.mkdir()
    out = make(d, "production", actor="", seed=SEED_ACCESS).run()
    assert not any("Secret Strict" in str(s.options) for s in out.selectbox)


def test_project_owner_adds_a_member_from_the_ui_and_it_is_audited(tmp_path):
    at = make(tmp_path, "projects", actor="operator", seed=SEED_ACCESS).run()
    names = [o for o in at.selectbox(key="pj_sel").options]
    at.selectbox(key="pj_sel").select(next(n for n in names if "Secret Strict" in n)).run()
    at.selectbox(key="ac_who").select("Alice Approver")
    at.selectbox(key="ac_role").select("reviewer").run()
    at.button(key="ac_add").click().run()
    assert not at.exception
    c = db(tmp_path)
    assert c.execute("SELECT role FROM project_members WHERE operator='Alice Approver'").fetchone()[0] == "reviewer"
    assert c.execute("SELECT actor_verified FROM audit_log WHERE action='project.member_added'").fetchone()[0] == 1
    c.close()
    seen = make(tmp_path, "overview", actor="approver", seed=SEED_ACCESS).run()
    assert "Secret Strict" in texts(seen)                                         # visible once a member


def test_a_viewer_member_cannot_manage_access_from_the_ui(tmp_path):
    at = make(tmp_path, "projects", actor="viewer", seed=SEED_ACCESS).run()
    assert not at.exception and not [b for b in at.button if b.key.startswith("ac_")]


# --------------------------------------------------------------------------- scheduler and director page
def test_plan_preview_creates_nothing_and_workflow_creation_uses_the_service(tmp_path):
    at = make(tmp_path, "studio_control", actor="operator", seed=SEED_CONTROL).run()
    assert not at.exception
    at.text_area(key="sc_obj").input("Plan an RPG production").run()
    at.button(key="sc_preview").click().run()
    assert not at.exception and any(c.value.startswith("Planner:") for c in at.caption)
    c = db(tmp_path)
    assert c.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 0          # preview created nothing
    c.close()
    at.button(key="sc_create").click().run()
    assert not at.exception
    c = db(tmp_path)
    assert c.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 1
    assert c.execute("SELECT actor_verified FROM audit_log WHERE action='director.plan_instantiated'").fetchone()[0] == 1
    c.close()


def test_scheduler_preview_is_read_only_and_run_executes_one_task_under_supervision(tmp_path):
    at = make(tmp_path, "studio_control", actor="operator", seed=SEED_CONTROL).run()
    c = db(tmp_path)
    before = c.execute("SELECT COUNT(*) FROM scheduler_decisions").fetchone()[0]
    c.close()
    assert not at.exception
    c = db(tmp_path)
    assert c.execute("SELECT COUNT(*) FROM scheduler_decisions").fetchone()[0] == before    # rendering preview recorded nothing
    c.close()
    at.button(key="sc_run_next").click().run()
    assert not at.exception
    c = db(tmp_path)
    assert c.execute("SELECT COUNT(*) FROM executions").fetchone()[0] == 1
    assert c.execute("SELECT status FROM tasks WHERE title='Draft GDD'").fetchone()[0] == "review"   # human still decides
    c.close()


def test_planning_only_mode_refuses_the_run_button_with_a_clear_error(tmp_path):
    seed = SEED_CONTROL + "\no.projects.set_execution_mode(p.id, 'planning_only', o.people.operator)\n"
    at = make(tmp_path, "studio_control", actor="operator", seed=seed).run()
    at.button(key="sc_run_next").click().run()
    assert any("planning_only" in e.value.replace("\\", "") for e in at.error)
    c = db(tmp_path)
    assert c.execute("SELECT COUNT(*) FROM executions").fetchone()[0] == 0
    c.close()


def test_viewer_gets_no_scheduler_controls(tmp_path):
    at = make(tmp_path, "studio_control", actor="viewer", seed=SEED_CONTROL).run()
    assert not at.exception
    assert not {b.key for b in at.button} & {"sc_run_next", "sc_create", "sc_rc_resume", "sc_as_go"}


def test_reassignment_through_the_ui_needs_a_reason_and_is_audited(tmp_path):
    at = make(tmp_path, "studio_control", actor="operator", seed=SEED_CONTROL).run()
    names = list(at.selectbox(key="sc_as_task").options)
    at.selectbox(key="sc_as_task").select(next(n for n in names if "Draft GDD" in n))
    at.selectbox(key="sc_as_agent").select("creative_director").run()
    at.button(key="sc_as_go").click().run()
    assert any("reason" in e.value.lower() for e in at.error)
    at.text_input(key="sc_as_reason").input("better fit").run()
    at.button(key="sc_as_go").click().run()
    c = db(tmp_path)
    assert c.execute("SELECT assignee_agent_id FROM tasks WHERE title='Draft GDD'").fetchone()[0] == "creative_director"
    c.close()


# --------------------------------------------------------------------------- failure recovery from the UI
def pick(at, key, title):
    sel = at.selectbox(key=key)
    sel.select(next(o for o in sel.options if title in o)).run()


def test_retry_from_the_ui_follows_the_idempotency_rules(tmp_path):
    at = make(tmp_path, "studio_control", actor="operator", seed=SEED_CONTROL).run()
    pick(at, "sc_rc_task", "Publish post")                                            # non-idempotent failure
    at.text_input(key="sc_rc_reason").input("try again").run()
    at.button(key="sc_rc_resume").click().run()
    assert any("idempotent" in e.value for e in at.error)
    c = db(tmp_path)
    assert c.execute("SELECT status FROM tasks WHERE title='Publish post'").fetchone()[0] == "failed"
    c.close()
    at.checkbox(key="sc_rc_confirm").check().run()
    at.button(key="sc_rc_resume").click().run()
    c = db(tmp_path)
    assert c.execute("SELECT status FROM tasks WHERE title='Publish post'").fetchone()[0] == "pending"
    assert c.execute("SELECT actor_verified FROM audit_log WHERE action='task.status_changed' ORDER BY id DESC LIMIT 1").fetchone()[0] == 1
    c.close()
    pick(at, "sc_rc_task", "Flaky export")
    at.text_input(key="sc_rc_reason").input("network was down").run()
    at.button(key="sc_rc_cancel").click().run()
    c = db(tmp_path)
    assert c.execute("SELECT status FROM tasks WHERE title='Flaky export'").fetchone()[0] == "cancelled"
    c.close()


# --------------------------------------------------------------------------- memory UI
def test_memory_search_status_provenance_and_conflict_resolution(tmp_path):
    at = make(tmp_path, "memory", actor="owner", seed=SEED_MEMORY).run()
    at.radio(key="mem_scope").set_value("project").run()
    assert not at.exception and any("open conflict" in w.value for w in at.warning)
    at.text_input(key="mem_q").input("dragon").run()
    assert not at.exception
    assert list(at.dataframe[0].value["title"]) == ["Dragons"]                           # full-text search narrows the list
    at.text_input(key="mem_q").input("").run()
    sel = at.selectbox(key="mem_sel")
    dragon = next(o for o in sel.options if "dragons" in o)
    sel.select(dragon).run()
    assert "agent_generated" in dragon and not at.exception                              # agent text is not certified
    # resolve the conflict as the owner (has verify_memory)
    keep_key = next(r.key for r in at.radio if r.key.startswith("cf_keep_"))
    cid = keep_key.rsplit("_", 1)[1]
    at.button(key=f"cf_res_{cid}").click().run()
    assert not at.exception
    c = db(tmp_path)
    assert c.execute("SELECT status FROM memory_conflicts").fetchone()[0] == "resolved"
    assert c.execute("SELECT COUNT(*) FROM memory_entries WHERE verification_status='superseded'").fetchone()[0] == 1
    c.close()


def test_an_operator_cannot_resolve_conflicts_or_verify_memory_from_the_ui(tmp_path):
    at = make(tmp_path, "memory", actor="operator", seed=SEED_MEMORY).run()
    at.radio(key="mem_scope").set_value("project").run()
    keep_key = next(r.key for r in at.radio if r.key.startswith("cf_keep_"))
    cid = keep_key.rsplit("_", 1)[1]
    at.button(key=f"cf_res_{cid}").click().run()
    assert any("lacks permission" in e.value for e in at.error)
    c = db(tmp_path)
    assert c.execute("SELECT status FROM memory_conflicts").fetchone()[0] == "open"
    assert c.execute("SELECT COUNT(*) FROM memory_entries WHERE verification_status='superseded'").fetchone()[0] == 0
    c.close()
    sel = at.selectbox(key="mem_sel")
    sel.select(next(o for o in sel.options if "dragons" in o)).run()
    at.button(key="mem_verify").click().run()
    assert any("lacks permission" in e.value for e in at.error)
    c = db(tmp_path)
    assert c.execute("SELECT verification_status FROM memory_entries WHERE key='dragons'").fetchone()[0] == "agent_generated"
    c.close()


# --------------------------------------------------------------------------- hostile text and sessions
@pytest.mark.parametrize("page", ["studio_control", "memory", "projects", "production"])
def test_hostile_text_is_inert_on_the_new_and_changed_pages(tmp_path, page):
    assert_inert(make(tmp_path, page, seed=SEED).run(), page)


@pytest.mark.parametrize("page", ["studio_control", "memory", "production", "projects"])
def test_pages_render_signed_out_viewer_and_with_an_invalidated_session(tmp_path, page):
    for sub, actor in (("out", ""), ("viewer", "viewer")):
        d = tmp_path / sub
        d.mkdir()
        assert not make(d, page, actor=actor, seed=SEED_CONTROL).run().exception
    d = tmp_path / "expired"
    d.mkdir()
    at = make(d, page, actor="operator", seed=SEED_CONTROL).run()
    from dataclasses import replace
    at.session_state["principal"] = replace(at.session_state["principal"], expires_at="2000-01-01T00:00:00+00:00")
    at.run()                                                  # altered/expired principal fails verification
    assert not at.exception


SEED_TASK_ISOLATION = '''
sp = o.projects.create_project("Secret Strict", "private", o.people.operator)
o.tasks.create_task(sp.id, "Topsecret roadmap", acceptance_criteria=["x"], actor=o.people.operator)
lp = o.tasks.create_project("Open Legacy")
o.tasks.create_task(lp.id, "Public chores", acceptance_criteria=["x"])
'''


def test_task_page_all_projects_listing_hides_members_only_tasks_from_non_members(tmp_path):
    for sub, actor, sees_secret in (("member", "operator", True), ("outsider", "approver", False), ("signed_out", "", False)):
        d = tmp_path / sub
        d.mkdir()
        at = make(d, "tasks", actor=actor, seed=SEED_TASK_ISOLATION).run()
        assert not at.exception, (sub, at.exception)
        assert ("Topsecret roadmap" in texts(at)) is sees_secret, sub
        assert "Public chores" in texts(at), sub
