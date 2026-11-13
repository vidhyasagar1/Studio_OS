"""The browser-test driver must never leave orphaned processes: parents AND children are killed, a failed start cleans up, a hung test is
cut off by the watchdog. Uses plain Python subprocesses (no Chrome needed), so it runs in the default suite."""
import subprocess
import sys
import textwrap
import time

import pytest

from tests.browser import cdp

PARENT_WITH_CHILD = textwrap.dedent("""
    import subprocess, sys, time
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    print(child.pid, flush=True)
    time.sleep(120)
""")


def alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        import os
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def start_parent():
    proc = cdp.track(subprocess.Popen([sys.executable, "-c", PARENT_WITH_CHILD], stdout=subprocess.PIPE, text=True))
    child_pid = int(proc.stdout.readline())
    return proc, child_pid


def wait_dead(pid: int, seconds: float = 10.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.2)
    return False


def test_kill_tree_stops_the_process_and_its_children():
    proc, child = start_parent()
    assert alive(proc.pid) and alive(child)
    cdp.kill_tree(proc)
    assert wait_dead(proc.pid) and wait_dead(child), "a child process survived (this is how Chrome renderers were orphaned)"
    assert proc.pid not in cdp._TRACKED


def test_the_watchdog_kills_everything_tracked_when_a_test_hangs():
    proc, child = start_parent()
    with cdp.Watchdog(0.5) as dog:
        time.sleep(2)                                   # the "hung test"
    assert dog.fired
    assert wait_dead(proc.pid) and wait_dead(child)


def test_the_watchdog_stays_quiet_for_a_test_that_finishes_in_time():
    proc, child = start_parent()
    try:
        with cdp.Watchdog(30) as dog:
            time.sleep(0.2)
        assert not dog.fired and alive(proc.pid)
    finally:
        cdp.kill_tree(proc)
        assert wait_dead(child)


def test_a_browser_that_fails_to_start_is_cleaned_up(tmp_path):
    """A 'browser' that runs but never exposes a debugging target: start() must raise AND leave no process behind."""
    fake = tmp_path / "fake_browser.cmd" if sys.platform == "win32" else tmp_path / "fake_browser.sh"
    if sys.platform == "win32":
        fake.write_text(f'@echo off\n"{sys.executable}" -c "import time; time.sleep(120)"\n', encoding="utf-8")
    else:
        fake.write_text(f'#!/bin/sh\n"{sys.executable}" -c "import time; time.sleep(120)"\n', encoding="utf-8")
        fake.chmod(0o755)
    b = cdp.Browser(fake, tmp_path / "profile", 9777)
    orig = time.time
    start = orig()
    # shorten the 30 s wait without touching production code: make the deadline pass quickly
    cdp.time.time = lambda: orig() + (orig() - start) * 30
    try:
        with pytest.raises(RuntimeError, match="debugging target"):
            b.start()
    finally:
        cdp.time.time = orig
    assert b.proc is not None and b.proc.poll() is not None, "the failed browser start left its process running"
    assert b.proc.pid not in cdp._TRACKED
