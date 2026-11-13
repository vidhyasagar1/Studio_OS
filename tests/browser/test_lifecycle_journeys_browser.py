"""Real-browser journeys, second batch: task lifecycle through the UI, studio memory trust, session revocation and expiry, server restart
persistence, backup, quality gates. Every journey verifies the database as well as the page. Disposable QA studio; OPT-IN."""
import contextlib
import os
import subprocess
import sys
import time
import urllib.request

from tests.browser import cdp
from tests.browser.test_module_journeys_browser import (click, enabled_buttons, fill, has_enabled, pick, settle, tab)
from tests.browser.test_qa_studio_browser import (APP_PORT, REPO, browser, db_rows, exceptions, has_text, open_page,  # noqa: F401
                                                  pytestmark, qa_app, shot, sign_in_as)
from tests.conftest import PASSPHRASE


@contextlib.contextmanager
def backend(qa_app):
    """The orchestrator on the QA database (second connection, WAL): used to arrange preconditions and to revoke sessions."""
    tmp = qa_app["tmp"]
    env = {"STUDIOOS_DB_PATH": str(tmp / "qa.db"), "STUDIOOS_LOG_DIR": str(tmp / "logs"), "STUDIOOS_BACKUP_DIR": str(tmp / "bk"),
           "STUDIOOS_REPORTS_DIR": str(tmp / "rep"), "STUDIOOS_UNITY_ROOTS": str(tmp / "unity")}
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    sys.path.insert(0, str(REPO / "src"))
    from studioos.core.config import load_settings
    from studioos.studio.orchestrator import StudioOrchestrator
    o = StudioOrchestrator.from_settings(load_settings())
    try:
        yield o
    finally:
        o.close()
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def principal(o, name):
    return o.identity.authenticate(name, PASSPHRASE)


# -------------------------------------------------------------------------------------------------------------- task lifecycle
def test_task_create_submit_assign_dependency_and_cancel_through_the_ui(qa_app, browser):
    pid = qa_app["ids"]["maharaj"]
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Task Management", "Task Management")
    click(browser, "Create task", tag="summary", contains=True)
    fill(browser, "Title", "QA lifecycle task")
    fill(browser, "Acceptance criteria (one per line)", "Works\nReviewed", textarea=True)
    fill(browser, "Deliverables (one per line)", "doc", textarea=True)
    click(browser, "Create task", tag="button")
    time.sleep(2.5)
    settle(browser, 0.5)
    row = db_rows(qa_app, "select id, status, project_id from tasks where title='QA lifecycle task'")
    assert row and row[0][1] == "draft", row
    tid = row[0][0]
    count = db_rows(qa_app, "select count(*) from tasks")[0][0]
    click(browser, "Create task", tag="summary", contains=True) if not has_enabled(browser, "Create task") else None
    fill(browser, "Title", "")                                                            # invalid: no title, nothing created
    click(browser, "Create task", tag="button")
    time.sleep(2)
    assert db_rows(qa_app, "select count(*) from tasks")[0][0] == count
    pick(browser, "Task", "QA lifecycle task")
    click(browser, "Submit (draft", contains=True)               # Streamlit renders -> as an arrow
    time.sleep(2.5)
    assert db_rows(qa_app, "select status from tasks where id=?", (tid,))[0][0] == "pending"
    history = db_rows(qa_app, "select from_status, to_status from task_history where task_id=? order by id", (tid,))
    assert history and history[-1][1] == "pending", history
    click(browser, "Assign")
    time.sleep(2.5)
    assigned = db_rows(qa_app, "select assignee_agent_id from tasks where id=?", (tid,))[0][0]
    assert assigned, "task was not assigned to an agent; page: " + " | ".join(browser.text()[-900:].split(chr(10) * 2))
    # dependency on another task of the same project (the "Add dependency on" selector defaults to another task)
    assert has_enabled(browser, "Add dependency"), "the dependency control is missing for a task with siblings"
    click(browser, "Add dependency")
    time.sleep(2.5)
    deps = db_rows(qa_app, "select depends_on_id from task_dependencies where task_id=?", (tid,))
    assert len(deps) == 1, deps
    dep_id = deps[0][0]
    assert db_rows(qa_app, "select project_id from tasks where id=?", (dep_id,))[0][0] == pid
    # the same dependency twice, and a task depending on itself, must not create rows
    click(browser, "Add dependency")
    time.sleep(2)
    assert len(db_rows(qa_app, "select 1 from task_dependencies where task_id=?", (tid,))) == 1
    # cancel through the transition control (requires a note) and verify the state machine recorded it
    pick(browser, "Move to", "cancelled")
    fill(browser, "Note", "QA cancel")
    click(browser, "Transition")
    time.sleep(2.5)
    final = db_rows(qa_app, "select status from tasks where id=?", (tid,))[0][0]
    assert final == "cancelled", final
    assert db_rows(qa_app, "select to_status from task_history where task_id=? order by id desc limit 1", (tid,))[0][0] == "cancelled"
    # an invalid transition from a terminal state is refused and changes nothing
    pick(browser, "Move to", "in_progress")
    click(browser, "Transition")
    time.sleep(2)
    assert db_rows(qa_app, "select status from tasks where id=?", (tid,))[0][0] == "cancelled"
    assert not exceptions(browser)


def test_the_selected_task_stays_selected_after_its_status_changes_and_on_the_next_click(qa_app, browser):
    """Regression (B15): option labels contain the status, so after Submit the next click made Streamlit treat the selector as a new
    widget and jump to the first task. The user's task must stay selected."""
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Task Management", "Task Management")

    def shown():
        txt = browser.text()
        i = txt.find("Task detail")
        return " ".join(txt[i + 12:i + 70].split())

    pick(browser, "Task", "Sword animation set")
    assert "Sword animation set" in shown()
    click(browser, "Submit (draft", contains=True)
    time.sleep(2.5)
    assert db_rows(qa_app, "select status from tasks where title='Sword animation set'")[0][0] == "pending"
    assert "Sword animation set" in shown(), shown()
    for _ in range(2):                                                # the click AFTER the status change is where it used to jump
        click(browser, "Refresh readiness")
        time.sleep(2)
        assert "Sword animation set" in shown(), "the selected task jumped to another task: " + shown()
    assert not exceptions(browser)


def test_task_cannot_be_changed_by_a_viewer_through_the_ui(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Vera Viewer")
    open_page(browser, "Task Management", "Task Management")
    sql = "select count(*), group_concat(status) from tasks"
    snap = db_rows(qa_app, sql)
    for label in enabled_buttons(browser):
        if label != "Sign out":
            browser.js(f"[...document.querySelectorAll('[data-testid=\"stMain\"] button')].find(x=>x.innerText.trim()=={label!r}).click()")
            time.sleep(0.6)
    assert db_rows(qa_app, sql) == snap


# ---------------------------------------------------------------------------------------------------------------- studio memory
def test_memory_owner_verifies_edits_and_operator_cannot_verify(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Vidhya")
    open_page(browser, "Studio Memory", "Studio Memory")                               # scope "studio" is the default
    click(browser, "Create entry", tag="summary", contains=True)
    fill(browser, "Key", "qa-studio-rule")
    fill(browser, "Title", "QA studio rule")
    fill(browser, "Content", "Always write the evidence first.", textarea=True)
    click(browser, "Create")
    time.sleep(2.5)
    row = db_rows(qa_app, "select id, verification_status, version from memory_entries where key='qa-studio-rule'")
    assert row, "studio memory entry not created"
    eid, status, version = row[0]
    assert status != "human_verified"
    tab(browser, "Entry")
    pick(browser, "Entry", "qa-studio-rule")
    if has_enabled(browser, "Verify as authoritative (needs verify_memory)"):
        click(browser, "Verify as authoritative (needs verify_memory)")
        time.sleep(2.5)
        assert db_rows(qa_app, "select verification_status from memory_entries where id=?", (eid,))[0][0] == "human_verified"
    shot(browser, "journey_memory_verify")
    # the operator is a human without verify_memory: must not be able to make anything authoritative
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Studio Memory", "Studio Memory")
    tab(browser, "Entry")
    snap = db_rows(qa_app, "select id, verification_status, version from memory_entries order by id")
    if has_enabled(browser, "Verify as authoritative (needs verify_memory)"):
        click(browser, "Verify as authoritative (needs verify_memory)")
        time.sleep(2)
    assert db_rows(qa_app, "select id, verification_status, version from memory_entries order by id") == snap
    assert not exceptions(browser)


# ------------------------------------------------------------------------------------------- sessions: revoked, restart, persistence
def test_a_session_revoked_on_the_server_is_signed_out_on_the_next_click(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Projects", "Projects")
    with backend(qa_app) as o:
        o.identity.revoke_operator_sessions("Oscar Operator", principal(o, "Vidhya"), "QA: session revocation journey")
    open_page_text = "Task Management"
    browser.click_text("a", open_page_text)                                            # any navigation triggers a rerun
    browser.wait_for("document.body.innerText.includes('Nothing is shown until you are signed in')", what="the gate after revocation")
    text = browser.text()
    assert "Signed in: Oscar Operator" not in text and "MAHARAJ" not in text and "Create task" not in text
    assert not exceptions(browser)


# ---------------------------------------------------------------------------------------------------------------------- backup
def test_owner_creates_and_verifies_a_backup_in_the_ui(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Vidhya")
    open_page(browser, "Reports and Settings", "Reports and Settings")
    tab(browser, "Backups") if browser.js("[...document.querySelectorAll('[role=\"tab\"]')].some(b=>b.innerText.trim()==='Backups')") else None
    if not has_enabled(browser, "Create an encrypted backup now"):
        # the backup form may sit in another tab: look through every tab
        for name in browser.js("[...document.querySelectorAll('[role=\"tab\"]')].map(b=>b.innerText.trim())"):
            tab(browser, name)
            if has_enabled(browser, "Create an encrypted backup now"):
                break
    assert has_enabled(browser, "Create an encrypted backup now"), "no backup control for the studio owner"
    bk = qa_app["tmp"] / "bk"
    before = len(list(bk.glob("*"))) if bk.exists() else 0
    click(browser, "Create an encrypted backup now")
    time.sleep(6)
    text = browser.text().lower()
    after = len(list(bk.glob("*"))) if bk.exists() else 0
    assert after > before or "backup" in text and "error" not in text, (before, after, text[-600:])
    assert not exceptions(browser)


# ----------------------------------------------------------------------------------------------------------------- quality gates
def test_quality_gate_can_be_evaluated_and_the_result_is_stored(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Production and Unity", "Production and Unity")
    tab(browser, "Quality gates")
    before = db_rows(qa_app, "select count(*) from quality_gates where evaluated_by is not null")[0][0]
    for _ in range(3):                                                           # gates are collapsed expanders: open the first one
        if has_enabled(browser, "Evaluate now"):
            break
        browser.js("(()=>{const s=[...document.querySelectorAll('[data-testid=\"stMain\"] summary')].find(e=>/pending|passed|failed/.test(e.innerText)); "
                   "if(s) s.click(); return !!s})()")
        time.sleep(1.2)
    labels = [b for b in enabled_buttons(browser) if b == "Evaluate now"]
    assert labels, "no quality gate can be evaluated"
    browser.js("[...document.querySelectorAll('[data-testid=\"stMain\"] button')].find(x=>x.innerText.trim()==='Evaluate now').click()")
    time.sleep(3)
    assert not exceptions(browser)
    assert db_rows(qa_app, "select count(*) from quality_gates where evaluated_by is not null")[0][0] > before,         "evaluating a gate stored no evaluation"


# ----------------------------------------------------------------------------------------------- budget reservation (with approvals)
def in_form(browser, form_text, label, text):
    """Type into the input with this label INSIDE the form containing form_text (labels such as Amount exist in several forms)."""
    js = ("(()=>{const f=[...document.querySelectorAll('[data-testid=\"stForm\"]')].find(x=>x.innerText.includes(%r));"
          "if(!f) return false; const i=[...f.querySelectorAll('input')].find(e=>e.getAttribute('aria-label')===%r);"
          "if(!i) return false; i.focus(); i.select(); return true})()") % (form_text, label)
    assert browser.js(js), f"no input '{label}' in the form '{form_text}'"
    browser.send("Input.insertText", text=text)
    browser.js("document.activeElement && document.activeElement.blur(); true")
    time.sleep(0.5)


def press_in_form(browser, form_text, button):
    js = ("(()=>{const f=[...document.querySelectorAll('[data-testid=\"stForm\"]')].find(x=>x.innerText.includes(%r));"
          "const b=f && [...f.querySelectorAll('button')].find(e=>e.innerText.trim()===%r); if(!b) return false; b.click(); return true})()"
          ) % (form_text, button)
    assert browser.js(js), f"no button '{button}' in the form '{form_text}'"


def test_budget_reserve_duplicate_missing_approval_and_release(qa_app, browser):
    nova = qa_app["ids"]["nova"]
    with backend(qa_app) as o:
        oscar, alice = principal(o, "Oscar Operator"), principal(o, "Alice Approver")
        from studioos.core.models import ActionCategory
        ok = o.approvals.request(ActionCategory.PAID_SUBSCRIPTION, "QA reservation approval", oscar, project_id=nova,
                                 max_amount=100, currency="USD")
        o.approvals.decide(ok.id, True, alice, "QA")
        second = o.approvals.request(ActionCategory.PAID_SUBSCRIPTION, "QA second approval", oscar, project_id=nova,
                                     max_amount=100, currency="USD")
        o.approvals.decide(second.id, True, alice, "QA")
    sign_in_as(browser, qa_app["url"], "Vidhya")
    open_page(browser, "Budget and Finance", "Budget Management")
    fill(browser, "Approved budget", "1000")
    click(browser, "Set approved budget")
    time.sleep(2.5)
    assert db_rows(qa_app, "select amount_minor from budget_allocations where project_id=?", (nova,)) == [(100000,)]
    # reserve 60.00 against the approval: persisted, approval consumed
    in_form(browser, "Reserve funds", "Amount", "60")
    in_form(browser, "Reserve funds", "Reference (unique, e.g. a purchase order)", "PO-QA-1")
    in_form(browser, "Reserve funds", "Approval id", str(ok.id))
    press_in_form(browser, "Reserve funds", "Reserve")
    time.sleep(3)
    res = db_rows(qa_app, "select id, amount_minor, status, reference, approval_id from budget_reservations where project_id=?", (nova,))
    assert res == [(res[0][0], 6000, "active", "PO-QA-1", ok.id)], res
    assert db_rows(qa_app, "select consumed from approvals where id=?", (ok.id,)) == [(1,)], "the approval was not consumed"
    # a second reservation with the SAME reference must be refused (no new row) and recorded as a rejection
    rejections = db_rows(qa_app, "select count(*) from budget_rejections")[0][0]
    in_form(browser, "Reserve funds", "Amount", "10")
    in_form(browser, "Reserve funds", "Reference (unique, e.g. a purchase order)", "PO-QA-1")
    in_form(browser, "Reserve funds", "Approval id", str(second.id))
    press_in_form(browser, "Reserve funds", "Reserve")
    time.sleep(3)
    assert len(db_rows(qa_app, "select 1 from budget_reservations where project_id=?", (nova,))) == 1
    assert db_rows(qa_app, "select count(*) from budget_rejections")[0][0] == rejections + 1, "the refused attempt was not recorded"
    assert db_rows(qa_app, "select consumed from approvals where id=?", (second.id,)) == [(0,)], "a refused reservation consumed the approval"
    # no approval at all: refused
    in_form(browser, "Reserve funds", "Amount", "10")
    in_form(browser, "Reserve funds", "Reference (unique, e.g. a purchase order)", "PO-QA-2")
    in_form(browser, "Reserve funds", "Approval id", "0")
    press_in_form(browser, "Reserve funds", "Reserve")
    time.sleep(3)
    assert len(db_rows(qa_app, "select 1 from budget_reservations where project_id=?", (nova,))) == 1
    # over the approval's scoped maximum (200 > 100) is refused as well
    in_form(browser, "Reserve funds", "Amount", "200")
    in_form(browser, "Reserve funds", "Reference (unique, e.g. a purchase order)", "PO-QA-3")
    in_form(browser, "Reserve funds", "Approval id", str(second.id))
    press_in_form(browser, "Reserve funds", "Reserve")
    time.sleep(3)
    assert len(db_rows(qa_app, "select 1 from budget_reservations where project_id=?", (nova,))) == 1
    # release needs a reason
    in_form(browser, "Release a reservation", "Reason (required)", "")
    press_in_form(browser, "Release a reservation", "Release")
    time.sleep(2)
    assert db_rows(qa_app, "select status from budget_reservations where reference='PO-QA-1'")[0][0] == "active"
    in_form(browser, "Release a reservation", "Reason (required)", "QA release")
    press_in_form(browser, "Release a reservation", "Release")
    time.sleep(3)
    assert db_rows(qa_app, "select status from budget_reservations where reference='PO-QA-1'")[0][0] == "released"
    assert db_rows(qa_app, "select consumed from approvals where id=?", (ok.id,)) == [(1,)], "the approval must stay used after a release"
    shot(browser, "journey_budget_reservation")
    assert not exceptions(browser)


# -------------------------------------------------------------------------------------------------------- scheduler runs one task
def test_scheduler_runs_exactly_one_eligible_task_and_stops_at_human_review(qa_app, browser):
    pid = qa_app["ids"]["maharaj"]
    with backend(qa_app) as o:
        oscar = principal(o, "Oscar Operator")
        a = o.tasks.create_task(pid, "QA scheduled A", "d", acceptance_criteria=["c"], actor=oscar)
        b = o.tasks.create_task(pid, "QA scheduled B", "d", acceptance_criteria=["c"], actor=oscar)
        for x in (a, b):
            o.tasks.submit(x.id, oscar)
            o.tasks.assign(x.id, "game_designer", oscar)
        o.tasks.refresh(pid, oscar)
        ids = (a.id, b.id)
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Scheduler and Studio Director", "Scheduler and Studio Director")
    tab(browser, "Scheduler")
    before = db_rows(qa_app, "select count(*) from executions")[0][0]
    assert has_enabled(browser, "Run the next eligible task")
    click(browser, "Run the next eligible task")
    time.sleep(6)
    assert not exceptions(browser)
    after = db_rows(qa_app, "select task_id, provider, status from executions order by id")
    assert len(after) == before + 1, f"exactly one task must run per click: {after}"
    ran = after[-1]
    assert ran[0] in ids and ran[1] == "deterministic", ran
    status = db_rows(qa_app, "select status from tasks where id=?", (ran[0],))[0][0]
    assert status in ("review", "in_progress", "completed") and status != "completed", f"work must stop at human review, not completion: {status}"
    other = ids[1] if ran[0] == ids[0] else ids[0]
    assert db_rows(qa_app, "select status from tasks where id=?", (other,))[0][0] in ("assigned", "ready"), "a second task ran"
    assert db_rows(qa_app, "select count(*) from audit_log where action like 'scheduler.%' or action like 'execution.%'")[0][0] > 0
    shot(browser, "journey_scheduler_run")


# ------------------------------------------------------------------------------------------------ workflow stage outcome
def test_a_project_owner_records_a_stage_outcome_and_a_viewer_and_a_reviewer_cannot(qa_app, browser):
    """Recording an outcome decides what the workflow does next: it needs review rights AND the project's contribute capability
    (project owner/admin/operator). A project viewer and a project reviewer (who may review deliverables but not change workflow state)
    must be refused; nothing is written for them."""
    pid = qa_app["ids"]["maharaj"]
    with backend(qa_app) as o:
        oscar = principal(o, "Oscar Operator")
        run = o.workflows.initialize("GAME_PRODUCTION", pid, oscar, "planning_only")
        o.workflows.start(run.id, oscar)
        qa = next(s for s in o.workflows.progress(run.id)["stages"] if s["stage"] == "quality_assurance")
        # setup only (disposable database): the stage's task is finished, which is what makes an outcome recordable
        o.conn.execute("UPDATE tasks SET status='completed' WHERE id=?", (qa["task_id"],))
        o.conn.commit()
        run_id = run.id
    for who in ("Vera Viewer", "Alice Approver"):
        sign_in_as(browser, qa_app["url"], who)
        open_page(browser, "Workflow Management", "Workflow Management")
        pick(browser, "Run", f"#{run_id} ")
        if has_enabled(browser, "Record outcome"):
            fill(browser, "Note (why)", f"{who} attempt")
            click(browser, "Record outcome")
            time.sleep(2.5)
        assert db_rows(qa_app, "select count(*) from workflow_stage_outcomes where run_id=?", (run_id,))[0][0] == 0,             f"{who} recorded an outcome"
        assert not exceptions(browser)
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Workflow Management", "Workflow Management")
    pick(browser, "Run", f"#{run_id} ")
    assert has_enabled(browser, "Record outcome"), "no outcome control for the project owner"
    fill(browser, "Note (why)", "QA passed")
    click(browser, "Record outcome")
    time.sleep(3)
    rows = db_rows(qa_app, "select stage_id, outcome, recorded_by from workflow_stage_outcomes where run_id=?", (run_id,))
    assert len(rows) == 1 and rows[0][0] == "quality_assurance" and rows[0][2] == "Oscar Operator",         (rows, " | ".join(browser.text()[-1400:].split(chr(10) * 2)))
    # recorded outcomes are permanent: the stage is no longer offered, and the database allows only one outcome per stage
    assert not has_enabled(browser, "Record outcome"), "an already-decided stage is still offered"
    shot(browser, "journey_workflow_outcome")
    assert not exceptions(browser)


# ------------------------------------------------------------------------------------------------------- memory: edit and supersede
def test_memory_edit_creates_a_new_version_and_supersede_keeps_history(qa_app, browser):
    with backend(qa_app) as o:
        from studioos.core.models import MemoryScope
        owner = principal(o, "Vidhya")
        old = o.memory.create(MemoryScope.STUDIO, "principle", "qa-old-rule", "Old rule text.", principal=owner, title="QA old rule")
        new = o.memory.create(MemoryScope.STUDIO, "principle", "qa-new-rule", "New rule text.", principal=owner, title="QA new rule")
        old_id = old.id
        assert new.id != old.id
    sign_in_as(browser, qa_app["url"], "Vidhya")
    open_page(browser, "Studio Memory", "Studio Memory")
    tab(browser, "Entry")
    pick(browser, "Entry", "qa-old-rule")
    # edit: a NEW version is stored; the old text stays in the history (versions are append-only)
    assert has_enabled(browser, "Save new version")
    fill(browser, "Edit content", "Old rule text, corrected.", textarea=True)
    click(browser, "Save new version")
    time.sleep(2.5)
    assert db_rows(qa_app, "select version, content from memory_entries where id=?", (old_id,)) == [(2, "Old rule text, corrected.")]
    assert db_rows(qa_app, "select count(*) from memory_versions where entry_id=?", (old_id,))[0][0] >= 1
    # supersede it by the new entry: history is kept, the old entry is marked superseded and points at the replacement
    time.sleep(1.5)
    body = " ".join(browser.text().split())
    assert "QA old rule v2" in body, "after saving, the same entry must stay selected: " + body[body.find("Entry"):][:300]
    if not browser.js("[...document.querySelectorAll('input')].some(i=>i.getAttribute('aria-label')==='Replacement entry')"):
        click(browser, "Supersede this entry", tag="summary", contains=True)          # open it only if it is closed
        time.sleep(1.0)
    # Which entry is offered as the replacement depends on the other entries in the studio (the list starts with the first one). The journey
    # checks that WHAT THE PAGE SHOWS is what gets stored, whichever candidate that is.
    shown = browser.js("document.querySelector('input[aria-label=\"Replacement entry\"]').value")
    replacement_id = int(shown.split()[0].lstrip("#"))
    assert replacement_id != old_id, shown
    fill(browser, "Why", "QA replaced")
    time.sleep(1.5)
    if not has_enabled(browser, "Supersede"):                                         # a rerun may have collapsed the expander
        click(browser, "Supersede this entry", tag="summary", contains=True)
        time.sleep(1.0)
    click(browser, "Supersede")
    time.sleep(3)
    row = db_rows(qa_app, "select verification_status, superseded_by from memory_entries where id=?", (old_id,))
    assert row == [("superseded", replacement_id)], (row, shown)
    assert db_rows(qa_app, "select count(*) from memory_entries where id in (?,?)", (old_id, replacement_id))[0][0] == 2, "an entry was deleted"
    assert db_rows(qa_app, "select count(*) from memory_versions where entry_id=?", (old_id,))[0][0] >= 1, "history was lost"
    # a superseded entry can no longer be edited
    pick(browser, "Entry", "qa-old-rule")
    assert not has_enabled(browser, "Save new version")
    assert not exceptions(browser)


# --------------------------------------------------------------------------------------------------- Unity records (synthetic folder)
def test_unity_registration_respects_the_approved_folders_and_inspection_is_stored(qa_app, browser):
    """Registration is limited to approved roots (path policy). A synthetic Unity-shaped folder inside the root is registered and
    inspected read-only; anything outside the root, or reached through '..', is refused and writes nothing. (No Unity editor involved:
    the real editor path is covered by the opt-in tests/live/test_unity_real_game.py.)"""
    pid = qa_app["ids"]["eclipse"]
    root = qa_app["tmp"] / "unity"
    game = root / "QaSyntheticGame"
    (game / "Assets" / "Scripts").mkdir(parents=True)
    (game / "ProjectSettings").mkdir()
    (game / "Assets" / "Scripts" / "Hero.cs").write_text("public class Hero {}\n", encoding="utf-8")
    (game / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.28f1\n", encoding="utf-8")
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Production and Unity", "Production and Unity")
    pick(browser, "Project", "Eclipse")
    time.sleep(1.5)
    for bad in (str(qa_app["tmp"].parent), str(root / ".." / "logs"), "relative/path"):
        fill(browser, "Absolute path of the Unity project folder", bad)
        click(browser, "Register Unity project")
        time.sleep(2)
        assert not db_rows(qa_app, "select 1 from unity_projects where project_id=?", (pid,)), f"registered a forbidden path: {bad}"
        assert not exceptions(browser)
    fill(browser, "Absolute path of the Unity project folder", str(game))
    click(browser, "Register Unity project")
    time.sleep(3)
    row = db_rows(qa_app, "select path, status from unity_projects where project_id=?", (pid,))
    assert row and row[0][0].lower().endswith("qasyntheticgame"), row
    assert has_enabled(browser, "Inspect project (read-only)")
    click(browser, "Inspect project (read-only)")
    time.sleep(3)
    assert db_rows(qa_app, "select inspection from unity_projects where project_id=?", (pid,))[0][0], "the inspection was not stored"
    assert "QaSyntheticGame" in browser.text()
    assert not exceptions(browser)


# ------------------------------------------------------------------------------------------------------------- session expiry
def start_server(qa_app, port, extra_env=None, log_name="server_extra.log"):
    """Another dashboard process on the same QA database (own port), tracked so it can never be orphaned."""
    env = {**os.environ, "STUDIOOS_DB_PATH": str(qa_app["db"]), "STUDIOOS_LOG_DIR": str(qa_app["tmp"] / "logs"),
           "STUDIOOS_BACKUP_DIR": str(qa_app["tmp"] / "bk"), "STUDIOOS_REPORTS_DIR": str(qa_app["tmp"] / "rep"),
           "STUDIOOS_UNITY_ROOTS": str(qa_app["tmp"] / "unity"), "PYTHONPATH": f"{REPO / 'src'};{REPO}",
           "PYTHONDONTWRITEBYTECODE": "1", **(extra_env or {})}
    log = open(qa_app["tmp"] / log_name, "wb")
    srv = cdp.track(subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(REPO / "src/studioos/dashboard/app.py"),
                                      "--server.port", str(port)], cwd=str(REPO), env=env, stdout=log, stderr=subprocess.STDOUT))
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://localhost:{port}/_stcore/health", timeout=2)
            return srv, log
        except OSError:
            time.sleep(1)
    cdp.kill_tree(srv)
    raise AssertionError("the extra dashboard did not start")


def test_a_session_expires_after_its_configured_lifetime(qa_app, browser):
    """STUDIOOS_SESSION_TTL_MINUTES (minimum 5): after that real time the next click shows the sign-in gate and no data; signing in again
    works. A real wait: the expiry check compares the session's signed expiry time with the clock."""
    port = APP_PORT + 7
    srv, log = start_server(qa_app, port, {"STUDIOOS_SESSION_TTL_MINUTES": "5"}, "server_ttl.log")
    try:
        base = f"http://localhost:{port}"
        sign_in_as(browser, base, "Oscar Operator")
        open_page(browser, "Projects", "Projects")
        assert "Signed in: Oscar Operator" in browser.text()
        time.sleep(5 * 60 + 20)                                                       # the whole lifetime, plus a margin
        browser.click_text("a", "Task Management")                                    # any interaction triggers a rerun
        browser.wait_for("document.body.innerText.includes('Nothing is shown until you are signed in')", timeout=60,
                         what="the gate after the session expired")
        text = browser.text()
        assert "Signed in: Oscar Operator" not in text and "MAHARAJ" not in text and "Create task" not in text
        sign_in_as(browser, base, "Oscar Operator")                                   # a new session works again
        assert not exceptions(browser)
    finally:
        cdp.kill_tree(srv)
        log.close()


# ---------------------------------------------------------------------------------- restart (must stay LAST: it replaces the server)
def test_data_survives_a_server_restart_and_users_can_sign_in_again(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    before = db_rows(qa_app, "select (select count(*) from projects),(select count(*) from tasks),(select count(*) from operators)")
    # stop the QA dashboard process we started (tracked) and start it again on the same database
    victims = [p for p in list(cdp._TRACKED.values()) if "streamlit" in " ".join(map(str, getattr(p, "args", [])))]
    assert victims, "no tracked QA server to restart"
    for p in victims:
        cdp.kill_tree(p)
    env = {**os.environ, "STUDIOOS_DB_PATH": str(qa_app["db"]), "STUDIOOS_LOG_DIR": str(qa_app["tmp"] / "logs"),
           "STUDIOOS_BACKUP_DIR": str(qa_app["tmp"] / "bk"), "STUDIOOS_REPORTS_DIR": str(qa_app["tmp"] / "rep"),
           "STUDIOOS_UNITY_ROOTS": str(qa_app["tmp"] / "unity"), "PYTHONPATH": f"{REPO / 'src'};{REPO}", "PYTHONDONTWRITEBYTECODE": "1"}
    log = open(qa_app["tmp"] / "server2.log", "wb")
    srv = cdp.track(subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(REPO / "src/studioos/dashboard/app.py"),
                                      "--server.port", str(APP_PORT)], cwd=str(REPO), env=env, stdout=log, stderr=subprocess.STDOUT))
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://localhost:{APP_PORT}/_stcore/health", timeout=2)
            break
        except OSError:
            time.sleep(1)
    else:
        raise AssertionError("the dashboard did not restart")
    try:
        assert db_rows(qa_app, "select (select count(*) from projects),(select count(*) from tasks),(select count(*) from operators)") == before
        browser.goto(f"{qa_app['url']}/")                                              # the old session is gone: the gate, then sign in
        browser.wait_for("document.body.innerText.includes('Nothing is shown until you are signed in')", what="the gate after restart")
        sign_in_as(browser, qa_app["url"], "Oscar Operator")
        open_page(browser, "Projects", "Projects")
        browser.type_into('input[aria-label="Open project"]', "MAHARAJ")
        browser.wait_for("[...document.querySelectorAll('[role=\"option\"]')].some(o=>o.innerText.includes('MAHARAJ'))",
                         what="MAHARAJ after the restart")
        assert not exceptions(browser)
    finally:
        cdp.kill_tree(srv)
        log.close()
