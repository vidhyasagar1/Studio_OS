"""Clean local setup through the real CLI, each command in its OWN process (so every step is also a restart): a brand-new empty data
directory -> init -> health -> first owner -> the data is still there in the next process -> health still passes -> a second operator needs
the owner. Uses only throwaway directories and a throwaway passphrase passed through the documented automation variable; the real
data/studioos.db is never touched."""
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
THROWAWAY = "Clean-Install-Check-9x"        # test-only value, used only on a temporary database


def run(tmp_path, *args, env_extra=None, expect=0):
    env = {**os.environ, "STUDIOOS_DB_PATH": str(tmp_path / "data" / "d.db"), "STUDIOOS_LOG_DIR": str(tmp_path / "logs"),
           "STUDIOOS_BACKUP_DIR": str(tmp_path / "bk"), "STUDIOOS_REPORTS_DIR": str(tmp_path / "rep"),
           "PYTHONPATH": str(REPO / "src"), "PYTHONDONTWRITEBYTECODE": "1", **(env_extra or {})}
    p = subprocess.run([sys.executable, "-m", "studioos.studio.main", *args], cwd=str(REPO), env=env, capture_output=True, text=True,
                       timeout=180)
    assert p.returncode == expect, f"{args}: rc={p.returncode}\n{p.stdout}\n{p.stderr}"
    return p.stdout


def test_a_clean_setup_initialises_persists_across_restarts_and_stays_healthy(tmp_path):
    out = run(tmp_path, "init")
    assert "database ready" in out and (tmp_path / "data" / "d.db").is_file()
    health = run(tmp_path, "health")
    assert "[OK] db:integrity" in health and "[OK] db:schema_current" in health and "FAIL" not in health
    assert "no operators configured" in run(tmp_path, "operators")                    # nothing is pre-created: no default account
    run(tmp_path, "operator-add", "Founder", env_extra={"STUDIOOS_NEW_OPERATOR_PASSPHRASE": THROWAWAY})
    listing = run(tmp_path, "operators")                                              # a NEW process: the data persisted
    assert "Founder" in listing and "owner" in listing and "active" in listing
    assert "FAIL" not in run(tmp_path, "health")
    assert THROWAWAY not in listing
    for f in (tmp_path / "logs").rglob("*"):
        if f.is_file():
            assert THROWAWAY not in f.read_text(errors="ignore"), f"the passphrase leaked into {f.name}"


def test_a_second_operator_cannot_be_created_without_the_owner_and_a_short_passphrase_is_refused(tmp_path):
    run(tmp_path, "init")
    run(tmp_path, "operator-add", "Founder", env_extra={"STUDIOOS_NEW_OPERATOR_PASSPHRASE": THROWAWAY})
    # the second operator needs an authenticated owner: with no owner passphrase the command must fail and create nothing
    run(tmp_path, "operator-add", "Intruder", "--role", "owner", env_extra={"STUDIOOS_NEW_OPERATOR_PASSPHRASE": THROWAWAY,
                                                                              "STUDIOOS_OPERATOR": "Founder",
                                                                              "STUDIOOS_OPERATOR_PASSPHRASE": "wrong-passphrase-123"}, expect=1)
    assert "Intruder" not in run(tmp_path, "operators")
    run(tmp_path, "operator-add", "Shorty", env_extra={"STUDIOOS_NEW_OPERATOR_PASSPHRASE": "short",
                                                       "STUDIOOS_OPERATOR": "Founder",
                                                       "STUDIOOS_OPERATOR_PASSPHRASE": THROWAWAY}, expect=1)
    assert "Shorty" not in run(tmp_path, "operators")
