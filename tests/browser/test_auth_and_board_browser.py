"""Real-browser authentication, cross-project and Kanban-layout tests. Every test starts a FRESH browser profile (no cookies, local/session
storage or auth state) against a disposable QA studio. OPT-IN: STUDIOOS_BROWSER_TESTS=1."""
import re
import time

import pytest

from tests.browser.test_qa_studio_browser import (PAGES, SIZES, browser, exceptions, has_text, open_page, pytestmark,  # noqa: F401
                                                  qa_app, shot, sign_in_as)

URL_PATHS = ["", "overview", "projects", "tasks", "agents", "workflows", "studio_control", "memory", "production", "approvals",
             "governance_overview", "budget", "security_access", "system_health", "reports_settings"]
PRIVATE = ["MAHARAJ", "Eclipse", "Nova", "Fort layout", "Combat prototype", "Sun mechanic", "Biome art", "Cell streaming spike",
           "QA: remove obsolete assets", "Historical Action RPG"]


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def leaked(text: str) -> list[str]:
    t = norm(text)
    return [p for p in PRIVATE if p in t]


# ---------------------------------------------------------------------------------- unauthenticated access (fresh context)
@pytest.mark.parametrize("path", URL_PATHS)
def test_every_protected_url_shows_only_the_sign_in_gate_to_a_fresh_browser(qa_app, browser, path):
    browser.goto(f"{qa_app['url']}/{path}")
    browser.wait_for("document.body.innerText.includes('Operator name')", what="the sign-in form")
    time.sleep(2.5)
    text = browser.text()
    assert "Sign in" in text and "Nothing is shown until you are signed in" in text
    if path == "tasks":
        shot(browser, "AFTER_anonymous_tasks_gate")
    assert not leaked(text), f"/{path} showed private data to an unauthenticated visitor: {leaked(text)}"
    for forbidden in ("Create task", "Create project", "Task Management", "Workflow Management", "Approval Center", "Studio Memory"):
        assert forbidden not in text, f"/{path} rendered '{forbidden}' without authentication"
    assert not exceptions(browser)


def test_the_board_view_cannot_be_reached_without_signing_in(qa_app, browser):
    """Regression: signed-out visitors could pick 'Board' and see tasks of members-only projects."""
    browser.goto(f"{qa_app['url']}/tasks")
    browser.wait_for("document.body.innerText.includes('Operator name')")
    time.sleep(2.5)
    assert browser.js("[...document.querySelectorAll('label')].filter(l=>l.innerText.trim()==='Board').length") == 0
    assert not leaked(browser.text())


def test_sign_out_refresh_and_a_new_browser_all_end_the_session(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Task Management", "Task Management")
    assert "Tasks shown" in browser.text() and "Create task" in browser.text()               # signed-in content is really there
    browser.js("location.reload()")                                                  # a refresh is a new Streamlit session
    browser.wait_for("document.body.innerText.includes('Operator name')", what="the gate after a refresh")
    time.sleep(2)
    assert "Nothing is shown until you are signed in" in browser.text() and not leaked(browser.text())
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    browser.click_text("button", "Sign out")
    browser.wait_for("document.body.innerText.includes('Operator name')")
    browser.goto(f"{qa_app['url']}/tasks")                                           # direct URL after signing out
    browser.wait_for("document.body.innerText.includes('Operator name')")
    time.sleep(2)
    assert "Nothing is shown until you are signed in" in browser.text() and not leaked(browser.text())


def test_wrong_credentials_never_open_a_session(qa_app, browser):
    browser.goto(f"{qa_app['url']}/")
    browser.wait_for("document.body.innerText.includes('Operator name')")
    time.sleep(1.5)
    browser.type_into('input[aria-label="Operator name"]', "Oscar Operator")
    browser.type_into('input[aria-label="Passphrase"]', "definitely-not-the-passphrase")
    browser.click_text("button", "Sign in")
    browser.wait_for("document.body.innerText.toLowerCase().includes('invalid operator name or passphrase')")
    time.sleep(1.5)
    assert "Signed in:" not in browser.text() and not leaked(browser.text())
    assert "Nothing is shown until you are signed in" in browser.text()


# ---------------------------------------------------------------------------------- cross-project access (signed in)
@pytest.mark.parametrize("who", ["Alice Approver", "Vera Viewer"])
def test_a_member_of_one_project_never_sees_another_projects_tasks(qa_app, browser, who):
    """Alice and Vera are members of MAHARAJ only. Eclipse (members: Oscar only) and its tasks must never show, in List or Board."""
    sign_in_as(browser, qa_app["url"], who)
    open_page(browser, "Task Management", "Task Management")
    browser.click_text("label", "Board")
    time.sleep(3)
    text = norm(browser.text())
    assert "Sun mechanic" not in text and "Biome art" not in text and "Eclipse" not in text
    assert "Fort layout" in text or "Combat prototype" in text, "the member should see their own project's tasks on the board"
    for nav, expect in (("Studio Overview", "Studio overview"), ("AI Workforce", "Agent Workforce"),
                        ("Scheduler and Studio Director", "Scheduler and Studio Director"),
                        ("Governance and Approvals", "Approval Center")):
        open_page(browser, nav, expect)
        t = norm(browser.text())
        assert "Sun mechanic" not in t and "Biome art" not in t and "Eclipse" not in t, f"{who} saw Eclipse data on {nav}"


# ---------------------------------------------------------------------------------- Kanban layout and metric consistency
def board_metrics(browser):
    return browser.js("""(()=>{const cols=[...document.querySelectorAll('.st-key-kanban [data-testid="stColumn"]')];
        const r=cols.map(c=>{const b=c.getBoundingClientRect(); return {w:Math.round(b.width), text:c.innerText.split('\\n')[0].trim(),
              n:parseInt((c.innerText.match(/(\\d+) tasks?/)||[0,-1])[1]),
              cards:[...c.querySelectorAll('strong')].filter(e=>/^#\d+$/.test(e.innerText.trim())).length}});
        const wrap=document.querySelector('.st-key-kanban [data-testid="stHorizontalBlock"]');
        const titles=[...document.querySelectorAll('.st-key-kanban strong')].filter(e=>/^#\d+$/.test(e.innerText.trim()))
              .map(e=>Math.round(e.parentElement.getBoundingClientRect().width));
        return {cols:r, scroll: wrap? wrap.scrollWidth>wrap.clientWidth : null, titleWidths:titles,
                pageOverflow: document.documentElement.scrollWidth - window.innerWidth}})()""")


@pytest.mark.parametrize("size", list(SIZES))
def test_the_kanban_board_is_readable_and_scrolls_instead_of_squeezing(qa_app, browser, size):
    w, h = SIZES[size]
    browser.send("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=size == "mobile")
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Task Management", "Task Management")
    browser.click_text("label", "Board")
    browser.wait_for("document.querySelectorAll('.st-key-kanban [data-testid=\"stColumn\"]').length >= 9", what="the board columns")
    time.sleep(1.5)
    m = board_metrics(browser)
    assert len(m["cols"]) >= 9
    assert all(c["w"] >= 260 for c in m["cols"]), f"{size}: a column is narrower than 260px: {[c['w'] for c in m['cols']]}"
    assert m["scroll"] is True, f"{size}: the board must scroll horizontally inside its own container"
    assert m["pageOverflow"] <= 4, f"{size}: the whole page overflows by {m['pageOverflow']}px"
    assert m["titleWidths"] and min(m["titleWidths"]) >= 150, f"{size}: task titles are squeezed: {m['titleWidths']}"
    shot(browser, f"AFTER_board_{size}")
    assert not exceptions(browser)


def metric_values(browser):
    return browser.js("""Object.fromEntries([...document.querySelectorAll('[data-testid="stMetric"]')].map(m=>{
        const l=m.querySelector('[data-testid="stMetricLabel"]').innerText.trim();
        return [l, parseInt(m.querySelector('[data-testid="stMetricValue"]').innerText)]}))""")


def test_board_list_and_metrics_describe_the_same_tasks(qa_app, browser):
    sign_in_as(browser, qa_app["url"], "Oscar Operator")
    open_page(browser, "Task Management", "Task Management")
    mv = metric_values(browser)
    groups = ["Draft", "Queued", "Active", "Done", "Needs attention"]
    assert mv["Tasks shown"] == sum(mv[g] for g in groups), f"metric tiles do not add up: {mv}"
    browser.click_text("label", "Board")
    browser.wait_for("document.querySelectorAll('.st-key-kanban [data-testid=\"stColumn\"]').length >= 9")
    time.sleep(1.5)
    m = board_metrics(browser)
    assert sum(c["n"] for c in m["cols"]) == mv["Tasks shown"], f"board columns {m['cols']} vs tasks shown {mv['Tasks shown']}"
    assert sum(c["cards"] for c in m["cols"]) == mv["Tasks shown"]
    assert any(c["text"].lower().startswith("cancelled") and c["n"] >= 1 for c in m["cols"]), "the cancelled task has a column"
    assert any(c["text"].lower().startswith("draft") and c["n"] >= 1 for c in m["cols"])
    assert any("No tasks in this column" in (norm(browser.text())) for _ in [0]), "empty columns explain themselves"
