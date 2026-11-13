"""Browser-test safety net: a per-test deadline that kills every browser and server this suite started (and only those), so a hung
test fails fast instead of hanging the whole run and leaving orphaned processes holding the debug and app ports."""
import os

import pytest

from tests.browser.cdp import Watchdog, kill_all_tracked

TEST_DEADLINE_SECONDS = float(os.environ.get("STUDIOOS_TEST_DEADLINE", "420"))


@pytest.fixture(autouse=True)
def _browser_test_deadline():
    with Watchdog(TEST_DEADLINE_SECONDS) as dog:
        yield
    if dog.fired:
        pytest.fail(f"browser test exceeded {TEST_DEADLINE_SECONDS:.0f}s; tracked browsers/servers were killed")


@pytest.fixture(scope="session", autouse=True)
def _no_orphans_after_the_session():
    yield
    kill_all_tracked()
