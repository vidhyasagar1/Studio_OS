"""WP11: Windows installation and operations. The REAL cmd scripts are run against a fresh COPY of the repository in a temporary folder
(its own data, logs and database), so nothing here touches the developer's data. setup.bat is run with STUDIOOS_PYTHON pointing at the
existing interpreter: in that mode the script creates no virtual environment and installs nothing (the normal pip path is not
exercised here because installing software is not allowed on this machine). The dashboard is really started on a free loopback port,
queried, and stopped."""
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.conftest import PASSPHRASE, REPO

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows scripts")

COPY_DIRS = ("src", "agents", "database", "scripts", ".streamlit")
COPY_FILES = ("pyproject.toml", "requirements.txt", ".env.example")
LIVE_DB = REPO / "data" / "studioos.db"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_copy(tmp: Path) -> Path:
    """Copy exactly the files an installation needs (tracked or untracked-but-not-ignored) into `tmp/studioos`."""
    out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "--", *COPY_DIRS, *COPY_FILES], cwd=REPO, capture_output=True,
                         text=True, check=True).stdout.split("\n")
    root = tmp / "studioos"
    for rel in filter(None, out):
        src = REPO / rel
        if src.is_file():
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
    return root


def env_for(extra=None) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("STUDIOOS_")}
    env.update({"STUDIOOS_PYTHON": sys.executable, "PYTHONDONTWRITEBYTECODE": "1", "STUDIOOS_EXTERNAL_API_ENABLED": "false"})
    env.update(extra or {})
    return env


def run(root: Path, script: str, *args, env=None, stdin="", timeout=300):
    return subprocess.run(["cmd", "/c", str(root / "scripts" / script), *args], cwd=root, env=env or env_for(), input=stdin, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)       # one stream: messages go to either


@pytest.fixture
def install(tmp_path):
    root = make_copy(tmp_path)
    before = (LIVE_DB.stat().st_size, LIVE_DB.stat().st_mtime_ns) if LIVE_DB.exists() else None
    yield root
    run(root, "stop.bat")                                                       # never leave a dashboard behind
    after = (LIVE_DB.stat().st_size, LIVE_DB.stat().st_mtime_ns) if LIVE_DB.exists() else None
    assert before == after, "a script touched the developer's real database"


def test_setup_in_a_fresh_copy_initializes_its_own_database_and_reports_ready(install):
    r = run(install, "setup.bat")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Using the interpreter from STUDIOOS_PYTHON" in r.stdout and "StudioOS is ready" in r.stdout
    assert (install / "data" / "studioos.db").is_file() and not (install / ".venv").exists()          # no venv created, no install
    assert "NO operators" in r.stdout or "operators" in r.stdout.lower()
    h = run(install, "health_check.bat")
    assert h.returncode == 0 and "OK" in h.stdout.upper(), h.stdout


def test_setup_refuses_a_missing_or_unsuitable_interpreter_and_installs_nothing(install):
    r = run(install, "setup.bat", env=env_for({"STUDIOOS_PYTHON": str(install / "nope" / "python.exe")}))
    assert r.returncode == 1 and "does not exist" in r.stdout and not (install / "data" / "studioos.db").exists()
    h = run(install, "health_check.bat", env=env_for({"STUDIOOS_PYTHON": str(install / "nope" / "python.exe")}))
    assert h.returncode == 1 and "not found" in h.stdout
    assert run(install, "start.bat", env=env_for({"STUDIOOS_PYTHON": str(install / "nope" / "python.exe")})).returncode == 1


def test_start_status_stop_lifecycle_is_safe_and_local(install):
    assert run(install, "setup.bat").returncode == 0
    port = free_port()
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", port))
    blocker.listen(1)
    busy = run(install, "start.bat", str(port))                                                      # port taken by another program
    blocker.close()
    assert busy.returncode == 1 and "already used by another program" in busy.stdout
    assert not (install / "data" / "run" / "dashboard.json").exists()

    started = run(install, "start.bat", str(port), timeout=200)
    assert started.returncode == 0, started.stdout + started.stderr
    assert f"http://localhost:{port}" in started.stdout
    rec = json.loads((install / "data" / "run" / "dashboard.json").read_text(encoding="utf-8"))
    assert rec["port"] == port and isinstance(rec["pid"], int) and isinstance(rec["identity"], int)
    st = run(install, "status.bat", "--port", str(port))
    assert st.returncode == 0 and json.JSONDecoder().raw_decode(st.stdout[st.stdout.index("{"):])[0]["healthy"] is True
    import urllib.request
    assert urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health", timeout=5).read() == b"ok"
    lan = socket.gethostbyname(socket.gethostname())
    if not lan.startswith("127."):
        with socket.socket() as s:                                                                    # not reachable on the network
            s.settimeout(2)
            assert s.connect_ex((lan, port)) != 0
    again = run(install, "start.bat", str(port))
    assert again.returncode == 1 and "already running" in again.stdout

    stopped = run(install, "stop.bat")
    assert stopped.returncode == 0 and "dashboard stopped" in stopped.stdout, stopped.stdout
    from studioos.studio.ops import port_in_use, process_identity
    assert process_identity(rec["pid"]) is None and not port_in_use(port)
    assert not (install / "data" / "run" / "dashboard.json").exists()
    nothing = run(install, "stop.bat")
    assert nothing.returncode == 0 and "nothing stopped" in nothing.stdout


def test_stop_never_kills_a_process_it_did_not_start(install):
    """A stale or tampered record naming a LIVE unrelated process (this very test process) must not terminate it."""
    from studioos.studio.ops import process_identity
    me = os.getpid()
    state = install / "data" / "run" / "dashboard.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"pid": me, "identity": process_identity(me) + 1, "port": 8501, "started_at": "x", "log": "x"}), encoding="utf-8")
    r = run(install, "stop.bat")
    assert r.returncode == 0 and "nothing was killed" in r.stdout and not state.exists()
    assert process_identity(me) is not None                                                           # we are still alive
    state.write_text("{not json", encoding="utf-8")
    assert "nothing stopped" in run(install, "stop.bat").stdout


def test_backup_and_restore_scripts_work_end_to_end_with_confirmations(install):
    assert run(install, "setup.bat").returncode == 0
    envp = env_for({"STUDIOOS_NEW_OPERATOR_PASSPHRASE": PASSPHRASE})
    add = subprocess.run([sys.executable, "-m", "studioos.studio.main", "operator-add", "Vidhya"], cwd=install, env={**envp, "PYTHONPATH": str(install / "src")},
                         capture_output=True, text=True)
    assert add.returncode == 0, add.stdout + add.stderr
    env = env_for({"STUDIOOS_OPERATOR": "Vidhya", "STUDIOOS_OPERATOR_PASSPHRASE": PASSPHRASE})
    b = run(install, "backup.bat", env=env)
    assert b.returncode == 0 and "backup written" in b.stdout, b.stdout + b.stderr
    files = sorted((install / "data" / "backups").glob("*.sobak"))
    assert len(files) == 1 and b"SQLite format" not in files[0].read_bytes()
    bid = files[0].stem
    assert bid in run(install, "backup.bat", "list", env=env).stdout
    assert run(install, "backup.bat", "verify", bid, env=env).returncode == 0
    no = run(install, "restore.bat", bid, env=env, stdin="no\n")                                        # wrong confirmation word
    assert no.returncode == 1 and "Cancelled" in no.stdout and not (install / "data" / "backups" / "restored").exists()
    yes = run(install, "restore.bat", bid, env=env, stdin="RESTORE\n")
    assert yes.returncode == 0 and "restored to" in yes.stdout, yes.stdout + yes.stderr
    assert len(list((install / "data" / "backups" / "restored").glob("*.db"))) == 1
    assert run(install, "restore.bat", env=env).returncode == 2                                           # usage
    # replacing the live database is refused while the dashboard runs, and nothing changes
    port = free_port()
    assert run(install, "start.bat", str(port), env=env, timeout=200).returncode == 0
    live_before = (install / "data" / "studioos.db").stat().st_mtime_ns
    refused = run(install, "restore.bat", bid, "replace-live", env=env, stdin="REPLACE\n")
    assert refused.returncode == 1 and "dashboard is running" in refused.stdout
    assert (install / "data" / "studioos.db").stat().st_mtime_ns == live_before
    assert run(install, "stop.bat", env=env).returncode == 0
    wrong = run(install, "restore.bat", bid, "replace-live", env=env, stdin="yes\n")
    assert wrong.returncode == 1 and "Cancelled" in wrong.stdout


def test_every_script_has_windows_line_endings_and_the_powershell_script_parses():
    for f in sorted((REPO / "scripts").glob("*.bat")):
        raw = f.read_bytes()
        assert b"\r\n" in raw and not re.search(rb"(?<!\r)\n", raw), f"{f.name} must use CRLF only"
    ps = REPO / "scripts" / "studioos.ps1"
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          f'$e=$null;$t=$null;[void][System.Management.Automation.Language.Parser]::ParseFile("{ps}",[ref]$t,[ref]$e); '
                          '"errors=" + $e.Count; $e | ForEach-Object { $_.Message }'], capture_output=True, text=True, timeout=60)
    assert out.stdout.splitlines()[0] == "errors=0", out.stdout
    text = ps.read_text(encoding="utf-8")
    for cmd in ("setup", "start", "stop", "status", "health", "backup", "backup-list", "backup-verify", "restore", "test"):
        assert f'"{cmd}"' in text, cmd
    for banned in ("Invoke-Expression", "iex ", "Remove-Item", "reg.exe", "netsh", "Invoke-WebRequest", "Set-ExecutionPolicy", "runas"):
        assert banned.lower() not in text.lower(), banned


def test_the_documentation_names_only_scripts_that_exist_and_covers_each_script():
    scripts = {p.name for p in (REPO / "scripts").iterdir()}
    named = set()
    for doc in ("README.md", "docs/INSTALLATION.md", "docs/OPERATIONAL_RUNBOOK.md", "docs/OPERATIONS.md", "docs/BACKUP_RESTORE.md",
                "docs/USER_GUIDE.md"):
        p = REPO / doc
        if p.is_file():
            named |= set(re.findall(r"scripts[\\/]([A-Za-z_]+\.(?:bat|ps1|sh))", p.read_text(encoding="utf-8")))
    assert named <= scripts, f"documented but missing: {sorted(named - scripts)}"
    install_doc = (REPO / "docs/INSTALLATION.md").read_text(encoding="utf-8")
    for needed in ("setup.bat", "start.bat", "stop.bat", "status.bat", "backup.bat", "restore.bat", "health_check.bat", "run_tests.bat",
                   "studioos.ps1", "STUDIOOS_PYTHON"):
        assert needed in install_doc, needed
