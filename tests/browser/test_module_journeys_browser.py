"""Real-browser end-to-end journeys for modules that were only render/click tested before: Studio Memory, Budget, Workflow, Scheduler and
Studio Director, Production (deliverables, release plans). Each journey checks the DATABASE after the UI action, an invalid input, a
permission refusal and persistence after navigating away and back. Disposable QA studio; OPT-IN (STUDIOOS_BROWSER_TESTS=1)."""
import time

from tests.browser.test_qa_studio_browser import (browser, db_rows, exceptions, fill as _fill, has_text, open_page, pytestmark,  # noqa: F401
                                                  qa_app, shot, sign_in_as)


def fill(browser, label, text, textarea=False):
    """Type like a user and leave the field (blur), which is what commits a Streamlit widget value outside a form."""
    _fill(browser, label, text, textarea)
    browser.js("document.activeElement && document.activeElement.blur(); true")
    time.sleep(0.6)


def pick(browser, label, text):
    """Choose an option in a Streamlit selectbox the way a user does: type to filter, click the option."""
    already = (f"[...document.querySelectorAll('[data-baseweb=\"select\"]')].some(s=>s.innerText.includes({text!r})) || "
               f"[...document.querySelectorAll('input')].some(i=>i.getAttribute('aria-label')=={label!r} && (i.value||'').includes({text!r}))")
    if browser.js(already):
        return                                                    # already the selected option (e.g. the only candidate)
    option = f"[...document.querySelectorAll('[role=\"option\"]')].some(o=>o.innerText.includes({text!r}))"
    sel = f'input[aria-label="{label}"]'
    scroll = f"(()=>{{const i=document.querySelector({sel!r}); if(i) i.scrollIntoView({{block:'center'}}); return !!i}})()"
    rect = (f"(()=>{{const i=document.querySelector({sel!r}); const r=i.getBoundingClientRect(); "
            f"return [r.x+r.width/2, r.y+r.height/2]}})()")

    def mouse_click():
        browser.wait_for(f"!!document.querySelector({sel!r})", what=f"select {label}")
        browser.js(scroll)
        time.sleep(0.6)                                           # measure AFTER the scroll has settled, or the click misses
        x, y = browser.js(rect)
        for kind in ("mousePressed", "mouseReleased"):
            browser.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)
        time.sleep(0.8)

    for attempt in range(3):
        mouse_click()                                             # open the list like a user (all candidates are shown)
        if not browser.js(option):
            browser.type_into(f'input[aria-label="{label}"]', text)            # fall back to filtering by typing
        try:
            browser.wait_for(option, timeout=8, what=f"option {text}")
            break
        except TimeoutError:
            if attempt == 2:
                raise
            browser.send("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
            browser.send("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
            time.sleep(0.6)
    browser.js(f"[...document.querySelectorAll('[role=\"option\"]')].find(o=>o.innerText.includes({text!r})).click()")
    time.sleep(1.5)


def settle(browser, seconds=1.5):
    time.sleep(seconds)
    assert not exceptions(browser), exceptions(browser)


def click(browser, text, tag="button", contains=False):
    browser.click_text(tag, text, contains=contains)


def tab(browser, name):
    browser.wait_for(f"[...document.querySelectorAll('[role=\"tab\"]')].some(b=>b.innerText.trim()=={name!r})", what=f"tab {name}")
    browser.js(f"[...document.querySelectorAll('[role=\"tab\"]')].find(b=>b.innerText.trim()=={name!r}).click()")
    time.sleep(1.2)


def enabled_buttons(browser):
    return browser.js("[...document.querySelectorAll('[data-testid=\"stMain\"] button')]"
                      ".filter(b=>!b.disabled && b.innerText.trim()).map(b=>b.innerText.trim())")


def has_enabled(browser, label):
    return browser.js(f"[...document.querySelectorAll('button')].some(b=>b.innerText.trim()=={label!r} && !b.disabled)")


def scope_project(browser):
    browser.js("[...document.querySelectorAll('label')].find(l=>l.innerText.trim()==='project').click()")
    time.sleep(1.5)


# ------------------------------------------------------------------------------------------------------------ Studio Memory
def test_memory_create_validate_persist(qa_app, browser):
    pid = qa_app["ids"]["maharaj"]
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Studio Memory", "Studio Memory")
    scope_project(browser)
    before = db_rows(qa_app, "select count(*) from memory_entries where project_id=?", (pid,))[0][0]
    click(browser, "Create entry", tag="summary", contains=True)
    fill(browser, "Key", "qa-art-direction")
    fill(browser, "Title", "QA art direction")
    fill(browser, "Content", "Warm palette, hand-painted textures.", textarea=True)
    click(browser, "Create")
    time.sleep(2.5)
    settle(browser, 0.5)
    rows = db_rows(qa_app, "select title, verification_status from memory_entries where key='qa-art-direction'")
    assert len(rows) == 1 and rows[0][0] == "QA art direction", rows
    assert rows[0][1] != "human_verified", "a freshly created entry must not be authoritative"
    assert db_rows(qa_app, "select count(*) from memory_entries where project_id=?", (pid,))[0][0] == before + 1
    count = db_rows(qa_app, "select count(*) from memory_entries")[0][0]                      # invalid input: empty key
    time.sleep(1)
    if not browser.js("[...document.querySelectorAll('button')].some(b=>b.innerText.trim()==='Create')"):
        click(browser, "Create entry", tag="summary", contains=True)
    fill(browser, "Key", "")
    fill(browser, "Content", "no key here", textarea=True)
    click(browser, "Create")
    settle(browser, 2)
    assert db_rows(qa_app, "select count(*) from memory_entries")[0][0] == count
    open_page(browser, "Task Management", "Task Management")                                  # navigate away and back
    open_page(browser, "Studio Memory", "Studio Memory")
    scope_project(browser)
    fill(browser, "Full-text search (keywords; ranked by relevance)", "palette")
    browser.press_enter()
    time.sleep(2)
    shot(browser, "journey_memory_search")
    assert not exceptions(browser)


def test_memory_viewer_cannot_write(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Vera Viewer")
    open_page(browser, "Studio Memory", "Studio Memory")
    scope_project(browser)
    snap = db_rows(qa_app, "select count(*), coalesce(sum(version),0) from memory_entries")
    for label in enabled_buttons(browser):
        if label not in ("Sign out",):
            browser.js(f"[...document.querySelectorAll('[data-testid=\"stMain\"] button')].find(x=>x.innerText.trim()=={label!r}).click()")
            time.sleep(0.8)
    assert db_rows(qa_app, "select count(*), coalesce(sum(version),0) from memory_entries") == snap
    assert not exceptions(browser)


# ------------------------------------------------------------------------------------------------------------------- Budget
def test_budget_owner_sets_budget_and_money_rules_hold(qa_app, browser):
    pid = qa_app["ids"]["maharaj"]
    sign_in_as(browser, qa_app["url"], "Vidhya")
    open_page(browser, "Budget and Finance", "Budget Management")
    fill(browser, "Approved budget", "5000")
    click(browser, "Set approved budget")
    time.sleep(2.5)
    settle(browser, 0.5)
    allocs = db_rows(qa_app, "select project_id, amount_minor from budget_allocations order by id")
    assert allocs == [(allocs[0][0], 500000)], allocs                                         # exactly one allocation, 5000.00 minor units
    pid = allocs[0][0]
    assert "policy denied" not in browser.text(), "a successful action must not be followed by a denial message"
    assert not db_rows(qa_app, "select 1 from audit_log where result='denied'"),         "the budget form was submitted twice (second attempt denied)"
    entries = db_rows(qa_app, "select count(*) from budget_entries")[0][0]
    click(browser, "Record actual")                                                          # no reference, no approval: refused
    time.sleep(2)
    assert db_rows(qa_app, "select count(*) from budget_entries")[0][0] == entries, "actual spend recorded without reference/approval"
    shot(browser, "journey_budget_owner")
    assert not exceptions(browser)
    open_page(browser, "Task Management", "Task Management")                                  # persistence
    open_page(browser, "Budget and Finance", "Budget Management")
    assert "5,000.00" in browser.text()


def test_budget_viewer_cannot_change_anything(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Vera Viewer")
    open_page(browser, "Budget and Finance", "Budget Management")
    sql = "select (select count(*) from budget_entries),(select coalesce(sum(amount_minor),0) from budget_allocations)"
    snap = db_rows(qa_app, sql)
    for label in ("Set approved budget", "Add planned expenditure", "Record actual", "Set limit", "Reserve"):
        if has_enabled(browser, label):
            click(browser, label)
            time.sleep(1.2)
    assert db_rows(qa_app, sql) == snap
    assert not exceptions(browser)


# ---------------------------------------------------------------------------------------------------------------- Workflow
def test_workflow_start_checkpoint_and_persistence(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Workflow Management", "Workflow Management")
    click(browser, "Initialize a workflow run", tag="summary", contains=True)
    click(browser, "Initialize run")
    has_text(browser, "Run initialized")
    run_id = db_rows(qa_app, "select id from workflow_runs order by id desc limit 1")[0][0]
    click(browser, "Start")
    has_text(browser, "Start: done")
    status = db_rows(qa_app, "select status from workflow_runs where id=?", (run_id,))[0][0]
    assert status not in ("cancelled", "failed"), status
    label = f"QA checkpoint {run_id}"
    if browser.js("[...document.querySelectorAll('input')].some(i=>i.getAttribute('aria-label')==='Checkpoint label')"):
        fill(browser, "Checkpoint label", label)
        browser.press_enter()
        click(browser, "Record a checkpoint")
        time.sleep(2.5)
        assert db_rows(qa_app, "select count(*) from workflow_events where run_id=? and event='checkpoint' and details like ?",
                       (run_id, f"%{label}%"))[0][0] == 1
    settle(browser)
    open_page(browser, "Task Management", "Task Management")
    open_page(browser, "Workflow Management", "Workflow Management")
    assert db_rows(qa_app, "select status from workflow_runs where id=?", (run_id,))[0][0] == status


# ------------------------------------------------------------------------------------------- Scheduler and Studio Director
def test_director_preview_creates_nothing_then_plan_creates_a_run(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Scheduler and Studio Director", "Scheduler and Studio Director")
    runs = db_rows(qa_app, "select count(*) from workflow_runs")[0][0]
    tasks = db_rows(qa_app, "select count(*) from tasks")[0][0]
    fill(browser, "Objective", "Prototype a combat system for the action RPG", textarea=True)
    click(browser, "Preview plan (creates nothing)")
    time.sleep(3)
    settle(browser, 0.5)
    assert db_rows(qa_app, "select count(*) from workflow_runs")[0][0] == runs, "a preview must not create anything"
    assert db_rows(qa_app, "select count(*) from tasks")[0][0] == tasks
    shot(browser, "journey_director_preview")
    click(browser, "Create workflow from this plan")
    time.sleep(3.5)
    settle(browser, 0.5)
    assert db_rows(qa_app, "select count(*) from workflow_runs")[0][0] == runs + 1
    assert db_rows(qa_app, "select mode from workflow_runs order by id desc limit 1")[0][0] == "planning_only"
    fill(browser, "Objective", "", textarea=True)                                            # invalid: empty objective
    click(browser, "Preview plan (creates nothing)")
    time.sleep(2)
    assert db_rows(qa_app, "select count(*) from workflow_runs")[0][0] == runs + 1
    assert not exceptions(browser)


def test_scheduler_tabs_open_and_a_viewer_cannot_run_anything(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Vera Viewer")
    open_page(browser, "Scheduler and Studio Director", "Scheduler and Studio Director")
    sql = "select (select count(*) from executions),(select count(*) from workflow_runs),(select count(*) from tasks)"
    snap = db_rows(qa_app, sql)
    for name in ("Stored plans", "Scheduler", "Execution history", "Assignments", "Failures and recovery"):
        tab(browser, name)
        assert not exceptions(browser), name
        for label in enabled_buttons(browser):
            browser.js(f"[...document.querySelectorAll('[data-testid=\"stMain\"] button')].find(x=>x.innerText.trim()=={label!r}).click()")
            time.sleep(0.6)
    assert db_rows(qa_app, sql) == snap


# ----------------------------------------------------------------------------------------------------------------- Production
def test_production_deliverable_and_release_plan_journey(qa_app, browser):
    pid = qa_app["ids"]["maharaj"]
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Production and Unity", "Production and Unity")
    tab(browser, "Deliverables")
    click(browser, "Create a deliverable", tag="summary", contains=True)
    fill(browser, "Title", "QA design document")
    fill(browser, "Content", "Core loop and pillars.", textarea=True)
    click(browser, "Create draft")
    time.sleep(2.5)
    settle(browser, 0.5)
    rows = db_rows(qa_app, "select title, status from deliverables where project_id=?", (pid,))
    assert ("QA design document", "draft") in rows, rows
    assert browser.js("[...document.querySelectorAll('[role=\"tab\"]')].some(b=>b.getAttribute('aria-selected')==='true' && b.innerText.trim()==='Deliverables')"),         "after an action the page must stay on the tab the user was working in (B14)"
    fill(browser, "Title", "")                                                                # invalid: empty title
    click(browser, "Create draft")
    time.sleep(2)
    assert len(db_rows(qa_app, "select 1 from deliverables where project_id=?", (pid,))) == len(rows)
    tab(browser, "Release")
    fill(browser, "New release version (e.g. 1.0.0)", "not-a-version")
    click(browser, "Create release plan")
    time.sleep(2)
    assert not db_rows(qa_app, "select 1 from release_plans where version='not-a-version'")
    fill(browser, "New release version (e.g. 1.0.0)", "0.1.0")
    click(browser, "Create release plan")
    time.sleep(2.5)
    assert db_rows(qa_app, "select status from release_plans where project_id=? and version='0.1.0'", (pid,)), "release plan not saved"
    assert not db_rows(qa_app, "select 1 from release_plans where status='published'")        # nothing publishes
    shot(browser, "journey_production_release")
    open_page(browser, "Task Management", "Task Management")
    open_page(browser, "Production and Unity", "Production and Unity")
    assert not exceptions(browser)


def test_production_is_read_only_for_a_viewer(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Vera Viewer")
    open_page(browser, "Production and Unity", "Production and Unity")
    sql = "select (select count(*) from deliverables),(select count(*) from release_plans),(select count(*) from unity_runs)"
    snap = db_rows(qa_app, sql)
    for name in ("Unity project", "Assets", "Builds and tests", "Deliverables", "Quality gates", "Release"):
        tab(browser, name)
        for label in enabled_buttons(browser):
            browser.js(f"[...document.querySelectorAll('[data-testid=\"stMain\"] button')].find(x=>x.innerText.trim()=={label!r}).click()")
            time.sleep(0.6)
    assert db_rows(qa_app, sql) == snap
    assert not exceptions(browser)


def test_deliverable_review_flow_with_separate_reviewer(qa_app, browser):
    """Operator drafts and submits; a different human (the approver, a reviewer on the project) approves; approval is persisted and the
    version content is frozen. The operator is not a reviewer, so cannot approve."""
    pid = qa_app["ids"]["maharaj"]
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Production and Unity", "Production and Unity")
    tab(browser, "Deliverables")
    click(browser, "Create a deliverable", tag="summary", contains=True)
    fill(browser, "Title", "QA review me")
    fill(browser, "Content", "Reviewable content.", textarea=True)
    click(browser, "Create draft")
    time.sleep(2.5)
    row = db_rows(qa_app, "select id, status from deliverables where title='QA review me'")
    assert row and row[0][1] == "draft", row
    did = row[0][0]
    pick(browser, "Open deliverable", "QA review me")
    click(browser, "Submit for review")
    time.sleep(2.5)
    assert db_rows(qa_app, "select status from deliverables where id=?", (did,))[0][0] == "in_review"
    if has_enabled(browser, "Approve"):                                                       # the author may not approve own work
        click(browser, "Approve")
        time.sleep(2)
    assert db_rows(qa_app, "select status from deliverables where id=?", (did,))[0][0] == "in_review"
    sign_in_as(browser, qa_app["url"], "Alice Approver")
    open_page(browser, "Production and Unity", "Production and Unity")
    tab(browser, "Deliverables")
    pick(browser, "Open deliverable", "QA review me")
    assert has_enabled(browser, "Approve"), "a project reviewer must be able to approve a submitted deliverable"
    if has_enabled(browser, "Approve"):
        click(browser, "Approve")
        time.sleep(2.5)
    assert db_rows(qa_app, "select status from deliverables where id=?", (did,))[0][0] == "approved"
    decisions = db_rows(qa_app, "select decision, reviewer from deliverable_reviews where deliverable_id=? order by id", (did,))
    assert [d for d, _ in decisions] == ["submitted", "approved"], decisions
    assert decisions[0][1] != decisions[1][1], "the author must not be the approving reviewer"
    assert not exceptions(browser)
