"""Real-browser verification (headless Chrome/Edge over the DevTools protocol) of the actual Streamlit app.

OPT-IN: slow and needs an installed browser. Run with  set STUDIOOS_BROWSER_TESTS=1  then
  pytest tests/browser -q
Without the variable (or without a browser) every test is SKIPPED, and reports must say so."""
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

from tests.browser.cdp import Browser, find_browser, kill_tree, track
from tests.conftest import PASSPHRASE, make_people

REPO = Path(__file__).resolve().parents[2]
APP_PORT, CDP_PORT = 8597, 9333
PWN = "window.__pwned=1;document.title='PWNED'"
HOSTILE = [f'<img src=x onerror="{PWN}">', f"<script>{PWN}</script>", f'<svg onload="{PWN}">',
           f'[click](javascript:{PWN})', f'"><iframe srcdoc="<script>parent.{PWN}</script>"></iframe>']

pytestmark = pytest.mark.skipif(os.environ.get("STUDIOOS_BROWSER_TESTS") != "1" or find_browser() is None,
                                reason="browser tests are opt-in (STUDIOOS_BROWSER_TESTS=1) and need Chrome or Edge")


@pytest.fixture(scope="module")
def app():
    tmp = Path(tempfile.mkdtemp(prefix="studioos_browser_"))
    env = {**os.environ, "STUDIOOS_DB_PATH": str(tmp / "b.db"), "STUDIOOS_LOG_DIR": str(tmp / "logs"),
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
        o.projects.create_project("Secret Strict", "private", people.operator)             # members-only, owner = operator
        o.tasks.create_project("Open Legacy")
        for i, bad in enumerate(HOSTILE):
            o.tasks.create_project(f"hostile-{i} {bad}", description=bad)
        o.close()
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    server_log = open(tmp / "server.log", "wb")                       # kept so a failing browser test can be diagnosed
    srv = track(subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(REPO / "src/studioos/dashboard/app.py"),
                            "--server.port", str(APP_PORT)], cwd=str(REPO), env=env,
                           stdout=server_log, stderr=subprocess.STDOUT))
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://localhost:{APP_PORT}/_stcore/health", timeout=2)
            break
        except OSError:
            time.sleep(1)
    else:
        kill_tree(srv)
        pytest.fail("the dashboard did not start")
    yield f"http://localhost:{APP_PORT}"
    kill_tree(srv)
    server_log.close()
    text = (tmp / "server.log").read_text(encoding="utf-8", errors="replace")
    if "Traceback" in text:
        print("\n--- dashboard server log (errors) ---\n" + text[-4000:])


@pytest.fixture
def browser(tmp_path):
    b = Browser(find_browser(), tmp_path / "profile", CDP_PORT).start()
    yield b
    b.stop()


def load(browser, app, page: str, expect: str) -> None:
    browser.goto(f"{app}/{page}")
    browser.wait_for(f"document.body && document.body.innerText.includes({expect!r})", what=f"'{expect}' on /{page}")


def open_tab(browser, label: str, expect: str, what: str, attempts: int = 3) -> None:
    """Open a tab and wait for its content. A click that lands before the tab has hydrated has no effect, so retry the click (a user
    would click again); the content check itself is unchanged and still fails if the tab never shows it."""
    for attempt in range(attempts):
        browser.click_text('[role="tab"]', label, contains=True)
        try:
            browser.wait_for(f"document.body.innerText.includes({expect!r})", timeout=12 if attempt < attempts - 1 else 40, what=what)
            return
        except TimeoutError:
            if attempt == attempts - 1:
                raise


def sign_in(browser, name: str, passphrase: str = PASSPHRASE) -> None:
    browser.type_into('input[aria-label="Operator name"]', name)
    browser.type_into('input[aria-label="Passphrase"]', passphrase)
    browser.click_text("button", "Sign in")


PAGES = {"overview": "Studio Overview", "projects": "Projects", "agents": "AI Workforce", "tasks": "Task Management",
         "workflows": "Workflow Management", "studio_control": "Scheduler and Studio Director",
         "approvals": "Approval Center", "budget": "Budget", "memory": "Studio Memory",
         "production": "Production and Unity", "reports_settings": "Reports and Settings",
         "governance_overview": "Governance Overview", "security_access": "Security and Access",
         "system_health": "System Health"}


def test_every_page_loads_in_a_real_browser_without_exceptions(app, browser):
    for path in PAGES:
        browser.goto(f"{app}/{path}")
        browser.wait_for("document.querySelector('[data-testid=\"stApp\"]') && document.body.innerText.length > 200",
                         what=f"/{path} to render")
        time.sleep(1.5)
        assert browser.js("document.querySelectorAll('[data-testid=\"stException\"]').length") == 0, path
        assert "Traceback" not in browser.text(), path
    assert browser.dialogs == []


def test_navigation_between_pages_works_from_the_sidebar(app, browser):
    load(browser, app, "", "Operator name")
    time.sleep(1.5)                                                      # let the first script run finish before typing
    assert browser.js("document.querySelectorAll('[data-testid=\"stSidebarNav\"] a').length") == 0   # no navigation before sign-in
    sign_in(browser, "Oscar Operator")
    browser.wait_for("document.body.innerText.includes('Signed in: Oscar Operator')", what="sign-in")
    browser.wait_for("document.querySelectorAll('[data-testid=\"stSidebarNav\"] a').length >= 14", what="the navigation after sign-in")
    links = browser.js("[...document.querySelectorAll('[data-testid=\"stSidebarNav\"] a')].map(a=>a.innerText.trim())")
    assert "Production and Unity" in links and "Scheduler and Studio Director" in links and len(links) >= 14
    browser.click_text("a", "Projects")
    browser.wait_for("location.pathname.endsWith('/projects')", what="navigation to /projects")
    browser.wait_for("document.body.innerText.includes('Create project')")


def test_hostile_text_never_executes_in_the_browser(app, browser):
    # Pages need a signed-in operator; one sign-in, then sidebar navigation (a URL load would start a new, signed-out session).
    load(browser, app, "", "Operator name")
    time.sleep(1.5)
    sign_in(browser, "Oscar Operator")
    browser.wait_for("document.body.innerText.includes('Signed in: Oscar Operator')", what="sign-in")
    expect = {"Projects": "Open project", "Studio Overview": "Project health", "Task Management": "Task Management",
              "Production and Unity": "Production and Unity"}
    for nav, text in expect.items():
        browser.wait_for("document.querySelectorAll('[data-testid=\"stSidebarNav\"] a').length >= 14", what="the navigation")
        browser.click_text("a", nav)
        browser.wait_for(f"document.body.innerText.includes({text!r})", what=f"page {nav}")
        time.sleep(2)
        assert browser.js("window.__pwned === undefined"), f"{nav}: injected script ran"
        assert browser.js("document.title !== 'PWNED'"), f"{nav}: title was hijacked"
    # open each hostile project on the Projects page: its name/description are rendered by the page itself
    browser.click_text("a", "Projects")
    browser.wait_for("document.body.innerText.includes('Open project')", what="the Projects page")
    for i in range(len(HOSTILE)):
        browser.type_into('input[aria-label="Open project"]', f"hostile-{i}")
        time.sleep(0.8)
        browser.press_enter()
        browser.wait_for(f"document.body.innerText.includes('hostile-{i}')", what=f"hostile-{i} to be shown")
        time.sleep(1.5)
        assert browser.js("window.__pwned === undefined"), f"hostile-{i}: injected script ran"
        assert browser.js("document.title !== 'PWNED'"), f"hostile-{i}: title hijacked"
        assert browser.js("document.querySelectorAll('[data-testid=\"stMain\"] img[src=\"x\"], "
                          "[data-testid=\"stMain\"] iframe, [data-testid=\"stMain\"] svg[onload], "
                          "[data-testid=\"stMain\"] a[href^=\"javascript:\"]').length") == 0, f"hostile-{i}: live element in DOM"
    assert browser.dialogs == []


def test_sign_in_wrong_passphrase_success_and_sign_out(app, browser):
    load(browser, app, "projects", "Operator name")
    sign_in(browser, "Oscar Operator", "wrong wrong wrong")
    browser.wait_for("document.body.innerText.toLowerCase().includes('invalid operator name or passphrase')",
                     what="a sign-in error")
    sign_in(browser, "Oscar Operator")
    browser.wait_for("document.body.innerText.includes('Signed in: Oscar Operator')", what="successful sign-in")
    browser.click_text("button", "Sign out")
    browser.wait_for("document.body.innerText.includes('Operator name')", what="signed-out state")
    browser.goto(f"{app}/projects")                                               # a fresh load is a fresh session
    browser.wait_for("document.body.innerText.includes('Operator name')", what="a reload to need sign-in again")


def test_viewer_is_read_only_and_operator_can_act(app, browser):
    load(browser, app, "projects", "Operator name")
    sign_in(browser, "Vera Viewer")
    browser.wait_for("document.body.innerText.includes('Signed in: Vera Viewer')")
    browser.wait_for("document.body.innerText.includes('read-only')", what="the read-only notice for a viewer")


def pick_project(browser, query: str) -> int:
    """Type into the project selector and report how many dropdown options contain the query (Enter selects the first)."""
    browser.type_into('input[aria-label="Open project"]', query)
    time.sleep(1.0)
    n = browser.js("[...document.querySelectorAll('[role=\"option\"]')].filter(o => o.innerText.includes(%r)).length" % query)
    if n:
        # Click the matching option instead of pressing Enter: Enter selects whatever is highlighted at that instant, which was a source of
        # intermittent failures when the dropdown had not finished filtering (the wrong project was selected).
        browser.click_text('[role="option"]', query, contains=True)
        time.sleep(1.5)
    return n


def test_project_isolation_in_the_browser(app, browser):
    load(browser, app, "projects", "Operator name")
    time.sleep(2)
    assert browser.js("document.querySelectorAll('input[aria-label=\"Open project\"]').length") == 0       # signed out: only the gate,
    assert "Secret Strict" not in browser.text() and "Open Legacy" not in browser.text()                   # no project of any kind
    sign_in(browser, "Alice Approver")                                                         # signed in, not a member
    browser.wait_for("document.body.innerText.includes('Signed in: Alice Approver')")
    time.sleep(2)
    assert pick_project(browser, "Secret") == 0 and "Secret Strict" not in browser.text()
    # The owner's selection is retried from a fresh sign-in: with the dashboard idle (checked with thread dumps) the page occasionally
    # keeps showing the previous project although the selector already shows the new one, a Streamlit/browser event-delivery flake that
    # also happened with the previous database layer. Only the POSITIVE step is retried; the "must not see" checks above are single-shot.
    for attempt in range(3):
        browser.goto(f"{app}/projects")
        browser.wait_for("document.body.innerText.includes('Operator name')")
        sign_in(browser, "Oscar Operator")                                                     # the project owner
        browser.wait_for("document.body.innerText.includes('Signed in: Oscar Operator')")
        time.sleep(2)
        assert pick_project(browser, "Secret") >= 1
        try:
            browser.wait_for("document.body.innerText.includes('Secret Strict')", timeout=15, what="the owner to see the project")
            break
        except TimeoutError:
            if attempt == 2:
                raise
    assert "Members-only" in browser.text()


def test_form_validation_error_is_shown_to_the_user(app, browser):
    load(browser, app, "projects", "Operator name")
    sign_in(browser, "Oscar Operator")
    browser.wait_for("document.body.innerText.includes('Signed in: Oscar Operator')")
    browser.click_text("summary", "Create project", contains=True)
    browser.wait_for("[...document.querySelectorAll('button')].some(b=>b.innerText.trim()==='Create')", what="the create form")
    browser.click_text("button", "Create")                                        # empty name
    browser.wait_for("document.body.innerText.toLowerCase().includes('project name required')", what="a validation error")
    assert browser.js("document.querySelectorAll('[data-testid=\"stException\"]').length") == 0


def test_the_server_listens_on_localhost_only(app):
    lan_ips = {i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)} - {"127.0.0.1"}
    if not lan_ips:
        pytest.skip("this machine has no non-loopback IPv4 address to probe")
    for ip in lan_ips:
        s = socket.socket()
        s.settimeout(3)
        try:
            assert s.connect_ex((ip, APP_PORT)) != 0, f"dashboard reachable on {ip}:{APP_PORT}"
        finally:
            s.close()
    s = socket.socket()
    s.settimeout(3)
    assert s.connect_ex(("127.0.0.1", APP_PORT)) == 0
    s.close()


def test_security_dashboard_role_restrictions_and_unauthorized_navigation(app, browser):
    # signed out: the page explains that sign-in is needed and shows no security data
    load(browser, app, "security_access", "Sign in")
    assert "Failed sign-ins" not in browser.text() and "Operators and sessions" not in browser.text()
    sign_in(browser, "Vera Viewer")
    browser.wait_for("document.body.innerText.includes('Signed in: Vera Viewer')")
    browser.click_text("a", "Security and Access")                       # sidebar navigation keeps the session
    browser.wait_for("document.body.innerText.includes('Project access')", what="the security page")
    open_tab(browser, "Security events", "manage_operators", "the viewer's permission notice")       # inactive tab panels are hidden: open each one
    open_tab(browser, "Operators and sessions", "Operator administration needs", "the operator-admin notice")
    assert "Failed sign-ins" not in browser.text() and "Disable operator" not in browser.text()
    browser.click_text("a", "System Health")                              # health is readable by any verified human
    browser.wait_for("document.body.innerText.includes('health check')", what="system health for a viewer")
    open_tab(browser, "Migrations", "Schema version", "the migrations tab")
    assert "20 / 20" in browser.text()
    browser.click_text("button", "Sign out")
    browser.wait_for("document.body.innerText.includes('Operator name')")
    sign_in(browser, "Vidhya")                                            # the studio owner sees the security data
    browser.wait_for("document.body.innerText.includes('Signed in: Vidhya')")
    browser.click_text("a", "Security and Access")
    browser.wait_for("document.body.innerText.includes('Project access')", what="the security page")
    open_tab(browser, "Security events", "Failed sign-ins", "security metrics for the owner")
    assert "Audit chain" in browser.text()
    open_tab(browser, "Operators and sessions", "Create operator", "operator administration for the owner")
    assert browser.js("document.querySelectorAll('[data-testid=\"stException\"]').length") == 0
    assert browser.dialogs == []
