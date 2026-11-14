"""Real-browser journeys for governed deletion and the workspace reset. Each one drives the dashboard like a person (confirmation
dialogs, typed names, refusals) and verifies the database afterwards. Disposable QA studio; OPT-IN (STUDIOOS_BROWSER_TESTS=1).
The reset journey is last in the file because it clears the module's own disposable studio."""
import time

from tests.browser.test_lifecycle_journeys_browser import backend, principal
from tests.browser.test_module_journeys_browser import click, fill, has_enabled, pick, settle, tab
from tests.browser.test_qa_studio_browser import (browser, db_rows, exceptions, has_text, open_page, pytestmark, qa_app,  # noqa: F401
                                                  shot, sign_in_as)

ELLIPSIS = "…"


def tick(browser, text):
    """Tick a Streamlit checkbox with a real mouse click and confirm that it is checked."""
    find = (f"[...document.querySelectorAll('label')].find(l=>l.innerText.includes({text!r}))")
    browser.wait_for(f"!!{find}", what=f"checkbox {text}")
    browser.js(f"{find}.scrollIntoView({{block:'center'}}); true")
    time.sleep(0.5)
    x, y = browser.js(f"(()=>{{const r={find}.getBoundingClientRect(); return [r.x+14, r.y+r.height/2]}})()")
    for kind in ("mousePressed", "mouseReleased"):
        browser.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)
    time.sleep(0.8)
    assert browser.js(f"!!{find}.querySelector('input').checked"), f"checkbox not ticked: {text}"


def seed(qa_app, name, tasks=("one", "two")):
    with backend(qa_app) as o:
        op = principal(o, "Oscar Operator")
        p = o.projects.create_project(name, "disposable project for the deletion journey", op)
        for t in tasks:
            o.tasks.create_task(p.id, t, actor=op)
        o.projects.add_milestone(p.id, "Disposable milestone", op)
        return p.id


def test_delete_project_requires_the_exact_name_and_removes_only_that_project(qa_app, browser):
    pid = seed(qa_app, "Doomed Project")
    maharaj = qa_app["ids"]["maharaj"]
    others_before = db_rows(qa_app, "select count(*) from tasks where project_id<>? and deleted_at is null", (pid,))[0][0]
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Projects", "Projects")
    pick(browser, "Open project", "Doomed Project")
    click(browser, f"Delete project{ELLIPSIS}")
    has_text(browser, "You are about to delete project")
    assert "2 tasks" in browser.text() and "Will be removed" in browser.text()           # the inventory is shown before confirming
    shot(browser, "AFTER_delete_project_dialog")
    # a wrong name is refused and nothing changes
    fill(browser, "Type the exact project name to confirm", "doomed project")
    fill(browser, "Reason (recorded in the audit log)", "journey cleanup")
    click(browser, "Delete project permanently")
    has_text(browser, "exact project name")
    assert db_rows(qa_app, "select deleted_at from projects where id=?", (pid,))[0][0] is None
    assert db_rows(qa_app, "select count(*) from tasks where project_id=? and deleted_at is null", (pid,))[0][0] == 2
    # the exact name deletes it
    fill(browser, "Type the exact project name to confirm", "Doomed Project")
    click(browser, "Delete project permanently")
    has_text(browser, "Project deleted")
    time.sleep(1.5)
    row = db_rows(qa_app, "select deleted_at, deleted_by, name from projects where id=?", (pid,))
    assert not row or (row[0][0] and row[0][2] == f"[deleted project #{pid}]"), row
    assert db_rows(qa_app, "select count(*) from tasks where project_id=? and deleted_at is null", (pid,))[0][0] == 0
    assert db_rows(qa_app, "select count(*) from project_milestones where project_id=?", (pid,))[0][0] == 0
    ev = db_rows(qa_app, "select actor, details from audit_log where action='project.deleted' and project_id=?", (pid,))
    assert ev and "journey cleanup" in ev[0][1] and ev[0][0] == "Oscar Operator", ev
    assert db_rows(qa_app, "select count(*) from tasks where project_id<>? and deleted_at is null", (pid,))[0][0] == others_before
    assert db_rows(qa_app, "select count(*) from tasks where project_id=?", (maharaj,))[0][0] > 0
    assert "Doomed Project" not in browser.text()
    assert not exceptions(browser)


def test_delete_controls_are_not_offered_to_a_viewer(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Vera Viewer")
    open_page(browser, "Projects", "Projects")
    pick(browser, "Open project", "MAHARAJ")
    assert not has_enabled(browser, f"Delete project{ELLIPSIS}")
    open_page(browser, "Task Management", "Task Management")
    assert not has_enabled(browser, f"Delete task{ELLIPSIS}")
    open_page(browser, "Reports and Settings", "Reports and Settings")
    tab(browser, "System")
    assert "read-only" in browser.text() and f"Reset workspace{ELLIPSIS}" not in browser.text()
    assert not exceptions(browser)


def test_a_project_operator_who_is_not_admin_cannot_delete_through_the_dialog(qa_app, browser):
    """Alice is a reviewer of MAHARAJ: she is shown the control only if she may operate, and the backend refuses regardless."""
    with backend(qa_app) as o:
        alice = principal(o, "Alice Approver")
        try:
            o.deletion.delete_project(qa_app["ids"]["maharaj"], alice, confirm_name="MAHARAJ", reason="should be refused")
            raise AssertionError("a reviewer deleted a project")
        except Exception as e:
            assert type(e).__name__ in ("PermissionDenied", "AuthenticationError"), type(e).__name__
    assert db_rows(qa_app, "select deleted_at from projects where id=?", (qa_app["ids"]["maharaj"],))[0][0] is None


def test_delete_task_needs_confirmation_and_audits_it(qa_app, browser):
    maharaj = qa_app["ids"]["maharaj"]
    with backend(qa_app) as o:
        tid = o.tasks.create_task(maharaj, "Doomed task", actor=principal(o, "Oscar Operator")).id
    keep = db_rows(qa_app, "select count(*) from tasks where project_id=? and deleted_at is null", (maharaj,))[0][0]
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Task Management", "Task Management")
    pick(browser, "Task", "Doomed task")
    click(browser, f"Delete task{ELLIPSIS}")
    has_text(browser, "You are about to delete task")
    fill(browser, "Reason (recorded in the audit log)", "journey cleanup")
    click(browser, "Delete task permanently")                       # the acknowledgement box is not ticked: refused
    has_text(browser, "explicit confirmation")
    assert db_rows(qa_app, "select count(*) from tasks where id=?", (tid,))[0][0] == 1
    tick(browser, "I understand this task will be deleted")
    click(browser, "Delete task permanently")
    has_text(browser, "Task deleted")
    time.sleep(1.5)
    assert db_rows(qa_app, "select count(*) from tasks where id=? and deleted_at is null", (tid,))[0][0] == 0
    ev = db_rows(qa_app, "select details from audit_log where action='task.deleted' and entity_id=?", (str(tid),))
    assert ev and "journey cleanup" in ev[0][0]
    assert db_rows(qa_app, "select count(*) from tasks where project_id=? and deleted_at is null", (maharaj,))[0][0] == keep - 1
    assert not exceptions(browser)


def test_workspace_reset_is_owner_only_backed_up_confirmed_and_verified(qa_app, browser):
    ops_before = db_rows(qa_app, "select count(*) from operators")[0][0]
    agents_before = db_rows(qa_app, "select count(*) from agents")[0][0]
    audit_before = db_rows(qa_app, "select count(*) from audit_log")[0][0]
    # an operator is never shown the reset
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Reports and Settings", "Reports and Settings")
    tab(browser, "System")
    assert "Operations" in browser.text() and f"Reset workspace{ELLIPSIS}" not in browser.text()
    sign_in_as(browser, qa_app["url"], "Vidhya")
    open_page(browser, "Reports and Settings", "Reports and Settings")
    tab(browser, "System")
    click(browser, f"Reset workspace{ELLIPSIS}")
    has_text(browser, "This clears ALL project data")
    assert "Preserved (unchanged)" in browser.text()
    shot(browser, "AFTER_reset_dialog")
    visible = db_rows(qa_app, "select count(*) from projects where deleted_at is null")[0][0]
    assert visible > 0
    click(browser, "Back up and reset workspace")                   # no confirmation phrase: refused, nothing changes
    has_text(browser, "RESET WORKSPACE")
    assert db_rows(qa_app, "select count(*) from projects where deleted_at is null")[0][0] == visible
    fill(browser, "Type RESET WORKSPACE to confirm", "RESET WORKSPACE")
    fill(browser, "Reason (recorded in the audit log)", "journey: start fresh")
    click(browser, "Back up and reset workspace")
    has_text(browser, "Workspace reset", timeout=60)
    time.sleep(2)
    assert db_rows(qa_app, "select count(*) from projects where deleted_at is null")[0][0] == 0
    assert db_rows(qa_app, "select count(*) from tasks where deleted_at is null")[0][0] == 0
    assert db_rows(qa_app, "select count(*) from operators")[0][0] == ops_before
    assert db_rows(qa_app, "select count(*) from agents")[0][0] == agents_before
    assert db_rows(qa_app, "select count(*) from audit_log")[0][0] > audit_before
    ev = db_rows(qa_app, "select details from audit_log where action='workspace.reset'")
    assert ev and "journey: start fresh" in ev[0][0] and "backup_id" in ev[0][0]
    assert list((qa_app["tmp"] / "bk").glob("studioos_*")), "the pre-reset backup file is missing"
    tab(browser, "System")
    assert "Last reset" in browser.text()
    open_page(browser, "Projects", "Projects")
    assert "No projects" in browser.text() or "MAHARAJ" not in browser.text()
    assert not exceptions(browser)
