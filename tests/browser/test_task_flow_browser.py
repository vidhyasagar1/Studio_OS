"""Real-browser journey for Task Management: sign in, create a task, submit it, and check layout at common screen sizes.
OPT-IN like the rest of tests/browser (set STUDIOOS_BROWSER_TESTS=1)."""
import time

import pytest

from tests.browser.test_browser import app, browser, load, sign_in  # noqa: F401  (fixtures + helpers)
from tests.browser.test_browser import pytestmark  # noqa: F401

SIZES = {"desktop": (1920, 1080), "laptop": (1366, 768), "tablet": (768, 1024), "mobile": (390, 844)}


def _signed_in_tasks(browser, app):
    load(browser, app, "tasks", "Operator name")
    sign_in(browser, "Oscar Operator")
    browser.wait_for("document.body.innerText.includes('Signed in: Oscar Operator')", what="sign-in")
    browser.wait_for("document.body.innerText.includes('Task Management')")


def test_create_then_submit_a_task_in_the_real_browser(app, browser):
    _signed_in_tasks(browser, app)
    browser.click_text("summary", "Create task", contains=True)
    browser.type_into('input[aria-label="Title"]', "E2E flow task")
    browser.type_into('textarea[aria-label="Acceptance criteria (one per line)"]', "It works")
    browser.click_text("button", "Create task")
    browser.wait_for("document.body.innerText.includes('Task created')", what="the creation notice")
    browser.wait_for("document.body.innerText.includes('E2E flow task priority normal')", what="the new task in the detail view")
    browser.wait_for("""(()=>{const b=[...document.querySelectorAll('button')].find(e=>e.innerText.includes('Submit (draft'));
                       return !!b && !b.disabled})()""", what="Submit to be visible and enabled for a draft task")
    browser.click_text("button", "Submit (draft", contains=True)
    browser.wait_for("document.body.innerText.includes('Submitted')", what="the submit notice")
    browser.wait_for("document.body.innerText.includes('E2E flow task priority normal') && document.body.innerText.includes('pending')"
                     " && !document.body.innerText.includes('Next step: click Submit')", what="the same task to show as pending")
    disabled = browser.js("""(()=>{const b=[...document.querySelectorAll('button')].find(e=>e.innerText.includes('Submit (draft'));
                          return !!b && b.disabled})()""")
    assert disabled, "Submit is visible but disabled once the task is no longer a draft"
    assert browser.js("document.querySelectorAll('[data-testid=\"stException\"]').length") == 0
    assert browser.dialogs == []


@pytest.mark.parametrize("name", list(SIZES))
def test_task_page_has_no_horizontal_overflow(app, browser, name):
    w, h = SIZES[name]
    browser.send("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=name == "mobile")
    _signed_in_tasks(browser, app)                                       # the page is only rendered for a signed-in operator
    time.sleep(2)
    over = browser.js("document.documentElement.scrollWidth - window.innerWidth")
    assert over <= 4, f"{name} {w}x{h}: page is {over}px wider than the viewport"
    assert browser.js("document.querySelectorAll('[data-testid=\"stException\"]').length") == 0
