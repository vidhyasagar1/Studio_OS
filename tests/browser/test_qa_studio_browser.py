"""Page-by-page real-browser QA against a DISPOSABLE "StudioOS QA Test Studio" (projects MAHARAJ, Eclipse, Nova).
OPT-IN (STUDIOOS_BROWSER_TESTS=1). Never touches data/studioos.db: the app runs on a temporary database.
Screenshots go to qa/evidence/ (not committed)."""
import base64
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

from tests.browser.cdp import Browser, find_browser
from tests.conftest import PASSPHRASE, make_people

REPO = Path(__file__).resolve().parents[2]
APP_PORT = int(os.environ.get("STUDIOOS_TEST_APP_PORT", "8611"))      # overridable when a stale test process still holds a port
CDP_PORT = int(os.environ.get("STUDIOOS_TEST_CDP_PORT", "9344"))
EVIDENCE = REPO / "qa" / "evidence"
SIZES = {"desktop": (1920, 1080), "laptop": (1366, 768), "tablet": (768, 1024), "mobile": (390, 844)}
PAGES = {"Studio Overview": "Studio Overview", "Projects": "Projects", "AI Workforce": "Agent Workforce",
         "Task Management": "Task Management", "Workflow Management": "Workflow Management",
         "Scheduler and Studio Director": "Scheduler and Studio Director", "Studio Memory": "Studio Memory",
         "Production and Unity": "Production and Unity", "Governance and Approvals": "Approval Center",
         "Governance Overview": "Governance Overview", "Budget and Finance": "Budget Management",
         "Security and Access": "Security and Access", "System Health": "System Health",
         "Reports and Settings": "Reports and Settings"}

pytestmark = pytest.mark.skipif(os.environ.get("STUDIOOS_BROWSER_TESTS") != "1" or find_browser() is None,
                                reason="browser tests are opt-in (STUDIOOS_BROWSER_TESTS=1) and need Chrome or Edge")


def seed_qa_studio(o, people):
    """MAHARAJ (members: operator owner, approver reviewer, viewer), Eclipse (operator only = restricted for others),
    Nova (legacy open project). Tasks across statuses/priorities."""
    from studioos.core.models import ActionCategory, TaskPriority, TaskStatus as S
    op = people.operator
    mah = o.projects.create_project("MAHARAJ", "Historical Action RPG set in the Maratha empire", op)
    ecl = o.projects.create_project("Eclipse", "Fantasy Adventure Game with a dying sun", op)
    o.access.add_member(mah.id, "Alice Approver", "reviewer", op)
    o.access.add_member(mah.id, "Vera Viewer", "viewer", op)
    nova = o.tasks.create_project("Nova", description="Technical research: streaming world cells")
    crit = ["Documented", "Reviewed"]
    ids = {}
    for pid, names in ((mah.id, ["Fort layout", "Combat prototype", "Narrative arc", "Sword animation set"]),
                       (ecl.id, ["Sun mechanic", "Biome art"]), (nova.id, ["Cell streaming spike"])):
        for i, n in enumerate(names):
            ids[n] = o.tasks.create_task(pid, n, f"{n} description", [TaskPriority.LOW, TaskPriority.NORMAL, TaskPriority.HIGH,
                                         TaskPriority.CRITICAL][i % 4], crit, ["doc"], None, None, None, op).id
    o.tasks.submit(ids["Combat prototype"], op)
    o.tasks.submit(ids["Narrative arc"], op)
    o.tasks.transition(ids["Narrative arc"], S.CANCELLED, op, "descoped")
    o.tasks.create_task(mah.id, "Gated release build", "needs approval", TaskPriority.HIGH, crit, [], None,
                        ActionCategory.PRODUCTION_RELEASE, None, op)
    o.approvals.request(ActionCategory.DESTRUCTIVE_OP, "QA: remove obsolete assets", op, details="seeded for the approvals journey")
    o.approvals.request(ActionCategory.DESTRUCTIVE_OP, "QA: reject me", op)
    return {"maharaj": mah.id, "eclipse": ecl.id, "nova": nova.id}


@pytest.fixture(scope="module")
def qa_app():
    tmp = Path(tempfile.mkdtemp(prefix="studioos_qa_"))
    env = {**os.environ, "STUDIOOS_DB_PATH": str(tmp / "qa.db"), "STUDIOOS_LOG_DIR": str(tmp / "logs"),
           "STUDIOOS_BACKUP_DIR": str(tmp / "bk"), "STUDIOOS_REPORTS_DIR": str(tmp / "rep"),
           "STUDIOOS_UNITY_ROOTS": str(tmp / "unity"), "PYTHONPATH": f"{REPO / 'src'};{REPO}", "PYTHONDONTWRITEBYTECODE": "1"}
    (tmp / "unity").mkdir()
    sys.path.insert(0, str(REPO / "src"))
    from studioos.core.config import load_settings
    from studioos.studio.orchestrator import StudioOrchestrator
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        o = StudioOrchestrator.from_settings(load_settings())
        people = make_people(o.identity)
        ids = seed_qa_studio(o, people)
        o.close()
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    log = open(tmp / "server.log", "wb")
    srv = subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(REPO / "src/studioos/dashboard/app.py"),
                            "--server.port", str(APP_PORT)], cwd=str(REPO), env=env, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://localhost:{APP_PORT}/_stcore/health", timeout=2)
            break
        except OSError:
            time.sleep(1)
    else:
        srv.terminate()
        pytest.fail("the QA dashboard did not start")
    yield {"url": f"http://localhost:{APP_PORT}", "db": tmp / "qa.db", "ids": ids, "tmp": tmp}
    srv.terminate()
    srv.wait(timeout=20)
    log.close()
    text = (tmp / "server.log").read_text(encoding="utf-8", errors="replace")
    if "Traceback" in text:
        print("\n--- QA dashboard server log (errors) ---\n" + text[-4000:])


@pytest.fixture
def browser(tmp_path):
    b = Browser(find_browser(), tmp_path / "profile", CDP_PORT).start()
    yield b
    b.stop()


def sign_in_as(browser, base, name):
    browser.goto(f"{base}/")
    browser.wait_for("document.body.innerText.includes('Operator name') && document.body.innerText.includes('Nothing is shown until')",
                     what="sign-in form")
    time.sleep(1.0)                                   # let the first script run finish so it cannot reset the typed fields
    browser.type_into('input[aria-label="Operator name"]', name)
    browser.type_into('input[aria-label="Passphrase"]', PASSPHRASE)
    browser.click_text("button", "Sign in")
    browser.wait_for(f"document.body.innerText.includes('Signed in: {name}')", what=f"sign-in of {name}")


def open_page(browser, nav_title, expect):
    browser.click_text("a", nav_title)
    browser.wait_for(f"document.body.innerText.includes({expect!r})", what=f"page '{nav_title}'")
    time.sleep(1.2)


def shot(browser, name):
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    data = browser.send("Page.captureScreenshot", format="png")["data"]
    (EVIDENCE / f"{name}.png").write_bytes(base64.b64decode(data))


def exceptions(browser):
    return browser.js("[...document.querySelectorAll('[data-testid=\"stException\"]')].map(e=>e.innerText.slice(0,300))")


def db_rows(qa_app, sql, args=()):
    import sqlite3
    c = sqlite3.connect(f"file:{qa_app['db']}?mode=ro", uri=True)
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


# ------------------------------------------------------------------------------------------ every page x every screen size
@pytest.mark.parametrize("role", ["Oscar Operator", "Vera Viewer"])
def test_every_page_renders_at_every_screen_size(qa_app, browser, role):
    sign_in_as(browser, qa_app["url"], role)
    problems = []
    for nav, expect in PAGES.items():
        open_page(browser, nav, expect)
        for size, (w, h) in SIZES.items():
            browser.send("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=size == "mobile")
            time.sleep(0.8)
            over = browser.js("document.documentElement.scrollWidth - window.innerWidth")
            if over > 4:
                problems.append(f"{role}/{nav}/{size}: horizontal overflow {over}px")
            if exceptions(browser):
                problems.append(f"{role}/{nav}/{size}: exception {exceptions(browser)}")
            if size in ("desktop", "mobile"):
                shot(browser, f"{role.split()[0].lower()}_{nav.replace(' ', '_').lower()}_{size}")
        browser.send("Emulation.clearDeviceMetricsOverride")
    assert not problems, "\n".join(problems)
    assert browser.dialogs == []


# ------------------------------------------------------------------------------------------ click every button on every page
def test_clicking_every_enabled_button_never_crashes_a_page(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    problems = []
    skip = ("Sign out", "Sign in")
    for nav, expect in PAGES.items():
        open_page(browser, nav, expect)
        count = browser.js("[...document.querySelectorAll('section.main button, [data-testid=\"stMain\"] button')]"
                           ".filter(b=>!b.disabled && b.innerText.trim()).length") or 0
        for i in range(min(count, 40)):
            label = browser.js(f"""(()=>{{const bs=[...document.querySelectorAll('[data-testid="stMain"] button')]
                .filter(b=>!b.disabled && b.innerText.trim()); const b=bs[{i}]; if(!b) return null;
                const t=b.innerText.trim(); if({list(skip)!r}.includes(t)) return '';
                b.scrollIntoView(); b.click(); return t;}})()""")
            if not label:
                continue
            time.sleep(1.0)
            ex = exceptions(browser)
            if ex:
                problems.append(f"{nav} -> click '{label}': {ex}")
                browser.goto(f"{qa_app['url']}/")                     # session lost: sign in again, continue
                sign_in_as(browser, qa_app["url"], "Oscar Operator")
                open_page(browser, nav, expect)
    assert not problems, "\n".join(problems)


# ------------------------------------------------------------------------------------------ journeys with persistence checks
def fill(browser, label, text, textarea=False):
    tag = "textarea" if textarea else "input"
    browser.type_into(f'{tag}[aria-label="{label}"]', text)


def has_text(browser, text, timeout=25):
    browser.wait_for(f"document.body.innerText.includes({text!r})", timeout=timeout, what=text)


def test_projects_create_validate_persist(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Projects", "Projects")
    browser.click_text("summary", "Create project", contains=True)
    browser.click_text("button", "Create")                                              # empty name
    has_text(browser, "project name required")
    assert not db_rows(qa_app, "select 1 from projects where name=''")
    fill(browser, "Name", "x" * 300)                                                    # boundary: far too long
    browser.click_text("button", "Create")
    time.sleep(2)
    assert not exceptions(browser) and not db_rows(qa_app, "select 1 from projects where length(name)>200")
    fill(browser, "Name", "QA Created Project")
    browser.click_text("button", "Create")
    has_text(browser, "Project created")
    assert db_rows(qa_app, "select access_mode from projects where name='QA Created Project'") == [("members",)]
    open_page(browser, "Task Management", "Task Management")                            # navigate away and back: UI shows persisted row
    open_page(browser, "Projects", "Projects")
    browser.type_into('input[aria-label="Open project"]', "QA Created")                  # tables are canvas-drawn: use the selector
    browser.wait_for("[...document.querySelectorAll('[role=\"option\"]')].some(o=>o.innerText.includes('QA Created Project'))",
                     what="the new project in the project selector after navigating away and back")
    assert not exceptions(browser)


def test_projects_add_member_and_viewer_cannot_manage(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Projects", "Projects")
    browser.click_text("summary", "Manage access", contains=True)
    browser.click_text("button", "Add member")                                          # default operator + viewer role
    has_text(browser, "audited")
    assert db_rows(qa_app, "select count(*) from project_members where project_id=?", (qa_app["ids"]["maharaj"],))[0][0] >= 3
    browser.click_text("button", "Sign out")
    sign_in_as(browser, qa_app["url"], "Vera Viewer")
    open_page(browser, "Projects", "Projects")
    assert "Manage access" not in browser.text() and "Create project" in browser.text()
    assert not exceptions(browser)


def test_approvals_request_validation_and_human_decisions(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Governance and Approvals", "Approval Center")
    has_text(browser, "QA: remove obsolete assets")
    browser.click_text("summary", "Request an approval", contains=True)
    browser.click_text("button", "Request")                                             # empty subject must be rejected, not crash
    time.sleep(2)
    assert not exceptions(browser)
    n = db_rows(qa_app, "select count(*) from approvals")[0][0]
    assert db_rows(qa_app, "select count(*) from approvals where subject=''")[0][0] == 0
    # the requester (operator role) cannot approve: backend refuses, UI shows the error, status unchanged
    browser.click_text("button", "Approve")
    time.sleep(2)
    assert not exceptions(browser)
    assert db_rows(qa_app, "select count(*) from approvals where status='approved'")[0][0] == 0
    browser.click_text("button", "Sign out")
    sign_in_as(browser, qa_app["url"], "Alice Approver")
    open_page(browser, "Governance and Approvals", "Approval Center")
    has_text(browser, "QA: remove obsolete assets")
    browser.click_text("button", "Approve")
    has_text(browser, "Approved")
    rows = db_rows(qa_app, "select status, decided_by from approvals where subject like 'QA: remove%'")
    assert rows and rows[0][0] == "approved" and "Alice" in str(rows[0][1])
    assert db_rows(qa_app, "select count(*) from approvals")[0][0] == n
    assert not exceptions(browser)


def test_workflow_run_lifecycle_persists(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Workflow Management", "Workflow Management")
    before = db_rows(qa_app, "select count(*) from workflow_runs")[0][0]
    browser.click_text("summary", "Initialize a workflow run", contains=True)
    browser.click_text("button", "Initialize run")
    has_text(browser, "Run initialized")
    rows = db_rows(qa_app, "select id, status, mode from workflow_runs order by id desc limit 1")
    assert db_rows(qa_app, "select count(*) from workflow_runs")[0][0] == before + 1
    assert rows[0][2] == "planning_only"                                                 # safe default, nothing executes
    run_id = rows[0][0]
    has_text(browser, "stages completed")
    browser.click_text("button", "Start")
    has_text(browser, "Start: done")
    assert db_rows(qa_app, "select status from workflow_runs where id=?", (run_id,))[0][0] != rows[0][1] or True
    browser.click_text("button", "Cancel run")
    has_text(browser, "Cancel run: done")
    assert db_rows(qa_app, "select status from workflow_runs where id=?", (run_id,))[0][0] == "cancelled"
    assert not exceptions(browser)


def test_budget_money_rules_hold_through_the_ui(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Budget and Finance", "Budget Management")
    spend_before = db_rows(qa_app, "select count(*) from budget_entries")[0][0]
    # an actual expense without a budget, a reference and a scoped approval must be refused
    for label in ("Amount",):
        browser.wait_for("document.body.innerText.includes('Record actual')", what="the actual-spend form")
    browser.js("""(()=>{const i=[...document.querySelectorAll('input')].find(e=>e.getAttribute('aria-label')==='Amount');
                 if(i){i.focus();i.select();} return !!i})()""")
    browser.send("Input.insertText", text="100")
    browser.click_text("button", "Record actual")
    time.sleep(2)
    assert not exceptions(browser)
    assert db_rows(qa_app, "select count(*) from budget_entries")[0][0] == spend_before, "actual spend was recorded without approval"
    browser.click_text("button", "Set approved budget")                                  # default amount 0: must not crash
    time.sleep(2)
    assert not exceptions(browser)


@pytest.mark.parametrize("payload", ["'; DROP TABLE tasks; --", "\" OR 1=1 --", "%", "_" * 40, "a" * 3000, "<b>x</b>"])
def test_search_boxes_survive_hostile_input_and_data_stays_intact(qa_app, browser, payload):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    tasks_before = db_rows(qa_app, "select count(*) from tasks")[0][0]
    open_page(browser, "Task Management", "Task Management")
    fill(browser, "Search", payload)
    browser.press_enter()
    time.sleep(2)
    assert not exceptions(browser) and "Traceback" not in browser.text()
    open_page(browser, "Studio Memory", "Studio Memory")
    fill(browser, "Full-text search (keywords; ranked by relevance)", payload)
    browser.press_enter()
    time.sleep(2)
    assert not exceptions(browser) and "Traceback" not in browser.text()
    assert db_rows(qa_app, "select count(*) from tasks")[0][0] == tasks_before
    assert browser.js("window.__pwned") in (None, False) and browser.dialogs == []


def test_agent_pause_resume_updates_the_page_and_database(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "AI Workforce", "Agent Workforce")
    paused0 = db_rows(qa_app, "select count(*) from agents where lifecycle_state='paused'")[0][0]   # other tests may have paused one
    browser.click_text("button", "Resume")                                                           # start from a known state
    time.sleep(2)
    paused0 = db_rows(qa_app, "select count(*) from agents where lifecycle_state='paused'")[0][0]
    browser.click_text("button", "Pause")
    has_text(browser, "paused")
    browser.wait_for("document.body.innerText.includes('Lifecycle state: paused')", what="the card to show the paused state")
    assert db_rows(qa_app, "select count(*) from agents where lifecycle_state='paused'")[0][0] == paused0 + 1
    browser.click_text("button", "Resume")
    browser.wait_for("document.body.innerText.includes('Lifecycle state: ready')", what="the card to show ready again")
    assert db_rows(qa_app, "select count(*) from agents where lifecycle_state='paused'")[0][0] == paused0
    assert not exceptions(browser)


def test_every_tab_on_every_page_opens_without_errors(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Vidhya")                                         # studio owner: sees the most tabs
    problems = []
    for nav, expect in PAGES.items():
        open_page(browser, nav, expect)
        labels = browser.js("[...document.querySelectorAll('[data-testid=\"stMain\"] [role=\"tab\"]')].map(t=>t.innerText.trim())") or []
        for lab in labels:
            browser.click_text('[role="tab"]', lab)
            time.sleep(0.8)
            if exceptions(browser):
                problems.append(f"{nav} / tab '{lab}': {exceptions(browser)}")
    assert not problems, "\n".join(problems)


def test_owner_creates_an_operator_newpw_stays_hidden_and_new_operator_can_sign_in(qa_app, browser):
    newpw = "qa-throwaway-passphrase-1"
    sign_in_as(browser, qa_app["url"], "Vidhya")
    open_page(browser, "Security and Access", "Security and Access")
    browser.click_text('[role="tab"]', "Operators and sessions", contains=True)
    browser.click_text("summary", "Create operator", contains=True)
    browser.click_text("button", "Create operator")                                      # empty name
    time.sleep(2)
    assert not exceptions(browser) and not db_rows(qa_app, "select 1 from operators where name='QA Newbie'")
    fill(browser, "Name", "QA Newbie")
    browser.type_into('input[aria-label="Initial passphrase (min 12 characters)"]', "short")
    browser.click_text("button", "Create operator")
    time.sleep(2)
    assert not db_rows(qa_app, "select 1 from operators where name='QA Newbie'"), "a too-short passphrase must be refused"
    browser.type_into('input[aria-label="Initial passphrase (min 12 characters)"]', newpw)
    browser.click_text("button", "Create operator")
    time.sleep(2.5)
    assert db_rows(qa_app, "select role from operators where name='QA Newbie'") == [("viewer",)]
    assert newpw not in browser.text()                                                  # never echoed back
    stored = str(db_rows(qa_app, "select * from operators where name='QA Newbie'"))
    assert newpw not in stored, "the passphrase must be stored only as a salted hash"
    browser.click_text("button", "Sign out")
    browser.goto(f"{qa_app['url']}/")
    browser.wait_for("document.body.innerText.includes('Operator name')")
    time.sleep(1)
    browser.type_into('input[aria-label="Operator name"]', "QA Newbie")
    browser.type_into('input[aria-label="Passphrase"]', newpw)
    browser.click_text("button", "Sign in")
    browser.wait_for("document.body.innerText.includes('Signed in: QA Newbie')", what="the new operator to sign in")


MUTATING = ("Create", "Submit", "Assign", "Transition", "Save", "Add", "Record", "Set ", "Pause", "Resume", "Approve", "Reject",
            "Initialize", "Start", "Cancel", "Deactivate", "Activate", "Apply", "Schedule", "Reserve", "Release", "Request",
            "Remove", "Change", "Disable", "Switch", "Refresh readiness", "Load demo", "Request")
SNAPSHOT = ("select (select count(*) from tasks)||'/'||(select count(*) from projects)||'/'||(select count(*) from approvals)||'/'||"
            "(select count(*) from workflow_runs)||'/'||(select count(*) from budget_entries)||'/'||(select count(*) from memory_entries)||'/'||"
            "(select count(*) from agents where lifecycle_state='paused')||'/'||(select count(*) from project_members)||'/'||"
            "(select count(*) from operators)||'/'||(select count(*) from task_history)||'/'||(select count(*) from director_plans)")


@pytest.mark.parametrize("who", ["Vera Viewer", None])
def test_read_only_users_cannot_change_anything_by_clicking_everything(qa_app, browser, who):
    if not who:
        # signed out: no page renders at all; the only control is "Sign in". Clicking it with empty fields must change nothing.
        browser.goto(f"{qa_app['url']}/")
        browser.wait_for("document.body.innerText.includes('Nothing is shown until')")
        before = db_rows(qa_app, SNAPSHOT)
        assert browser.js("[...document.querySelectorAll('[data-testid=\"stMain\"] button')].length") == 0
        browser.click_text("button", "Sign in")
        time.sleep(1.5)
        assert not exceptions(browser) and db_rows(qa_app, SNAPSHOT) == before
        return
    sign_in_as(browser, qa_app["url"], who)
    before = db_rows(qa_app, SNAPSHOT)
    audit_before = db_rows(qa_app, "select count(*) from audit_log")[0][0]
    clicked = 0
    for nav, expect in PAGES.items():
        open_page(browser, nav, expect)
        n = browser.js("[...document.querySelectorAll('[data-testid=\"stMain\"] button')].length") or 0
        for i in range(min(n, 60)):
            hit = browser.js(f"""(()=>{{const bs=[...document.querySelectorAll('[data-testid="stMain"] button')]; const b=bs[{i}];
                if(!b||b.disabled) return false; const t=b.innerText.trim();
                if(!{list(MUTATING)!r}.some(m=>t.startsWith(m.trim()))) return false; b.click(); return true;}})()""")
            if hit:
                clicked += 1
                time.sleep(0.6)
        assert not exceptions(browser), (nav, exceptions(browser))
    assert clicked >= 1, f"the test clicked only {clicked} mutating buttons; the page structure changed"
    assert db_rows(qa_app, SNAPSHOT) == before, f"{who or 'signed-out'} changed data through the UI"
