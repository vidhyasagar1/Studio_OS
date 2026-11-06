import json
import logging
import sqlite3

import pytest
from pydantic import ValidationError

from studioos.core import migrations
from studioos.core.config import Settings, load_settings, parse_env_file
from studioos.core.database import (backup_database, connect, init_db, open_db, transaction,
                                    utcnow_iso)
from studioos.core.exceptions import ValidationFailed
from studioos.core.health import all_ok, run_health_checks
from studioos.core.logging_config import JsonFormatter, redact, redact_obj
from studioos.core.models import Task
from studioos.core.permissions import AgentPermission, require_permission, validate_permissions


@pytest.fixture
def conn():
    c = init_db(":memory:")
    yield c
    c.close()


def test_migrations_apply_and_track_version(conn):
    assert migrations.pending(conn) == []
    assert migrations.current_version(conn) == migrations.latest_version() == 18
    assert len(migrations.applied_versions(conn)) == 18
    assert migrations.migrate(conn) == []   # idempotent
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"agents", "tasks", "approvals", "budget_entries", "audit_log", "memory_entries",
            "workflow_runs", "executions", "unity_builds", "operators", "budget_allocations",
            "budget_rejections", "usage_records", "governance_unlock"} <= tables


def test_failed_migration_rolls_back(tmp_path):
    (tmp_path / "001_ok.sql").write_text("CREATE TABLE a (x INTEGER);")
    (tmp_path / "002_bad.sql").write_text("CREATE TABLE b (x INTEGER); INSERT INTO nope VALUES (1);")
    c = connect(":memory:")
    with pytest.raises(Exception, match="002_bad"):
        migrations.migrate(c, tmp_path)
    names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "a" in names and "b" not in names
    assert migrations.applied_versions(c) == ["001_ok"]


def test_bad_migration_name_rejected(tmp_path):
    (tmp_path / "x.sql").write_text("")
    with pytest.raises(Exception):
        migrations.discover(tmp_path)


def test_foreign_keys_enforced(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO tasks (project_id,title,created_at,updated_at) VALUES (999,'x','t','t')")


def test_transaction_commit_rollback_and_nesting(conn):
    now = utcnow_iso()
    with transaction(conn):
        conn.execute("INSERT INTO projects (name,created_at) VALUES ('a',?)", (now,))
    with pytest.raises(RuntimeError):
        with transaction(conn):
            conn.execute("INSERT INTO projects (name,created_at) VALUES ('b',?)", (now,))
            raise RuntimeError("boom")
    with transaction(conn):
        conn.execute("INSERT INTO projects (name,created_at) VALUES ('c',?)", (now,))
        with pytest.raises(RuntimeError):
            with transaction(conn):  # inner rollback only
                conn.execute("INSERT INTO projects (name,created_at) VALUES ('d',?)", (now,))
                raise RuntimeError
    names = [r[0] for r in conn.execute("SELECT name FROM projects ORDER BY name")]
    assert names == ["a", "c"]
    assert not conn.in_transaction


def test_unique_ids_and_utc_timestamps(conn):
    now = utcnow_iso()
    assert now.endswith("+00:00")
    for n in "ab":
        conn.execute("INSERT INTO projects (name,created_at) VALUES (?,?)", (n, now))
    uids = [r[0] for r in conn.execute("SELECT uid FROM projects")]
    assert len(set(uids)) == 2 and all(len(u) == 32 for u in uids)


def test_audit_log_is_append_only(conn):
    conn.execute("INSERT INTO audit_log (at,actor,actor_type,category,action,row_hash) VALUES ('t','a','user','c','x','h')")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE audit_log SET action='y'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM audit_log")


def test_file_db_wal_open_db_and_backup(tmp_path):
    path = tmp_path / "d" / "t.db"
    c = init_db(path)
    assert c.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    c.execute("INSERT INTO projects (name,created_at) VALUES ('p','t')")
    b1 = backup_database(c, tmp_path / "bk", keep=2)
    b2 = backup_database(c, tmp_path / "bk", keep=2)
    b3 = backup_database(c, tmp_path / "bk", keep=2)
    assert b1 != b2 != b3 and len(list((tmp_path / "bk").glob("*.db"))) == 2
    c.close()
    with open_db(b3) as restored:
        assert restored.execute("SELECT name FROM projects").fetchone()[0] == "p"


def test_settings_and_secret_hiding(tmp_path):
    envf = tmp_path / ".env"
    envf.write_text('STUDIOOS_LOG_LEVEL=debug\nSTUDIOOS_ANTHROPIC_API_KEY="sk-supersecret123"\n'
                    'STUDIOOS_EXTERNAL_API_ENABLED=false\n')
    s = load_settings(env={}, env_file=envf)
    assert s.log_level == "DEBUG" and s.external_api_enabled is False
    for text in (repr(s), str(s), json.dumps(s.public_dict())):
        assert "supersecret" not in text
    assert load_settings(env={"STUDIOOS_LOG_LEVEL": "warning"}, env_file=envf).log_level == "WARNING"
    assert parse_env_file(tmp_path / "missing") == {}
    with pytest.raises(ValidationError):
        Settings(execution_timeout_seconds=0)


def test_log_redaction():
    assert "sk-abcdefgh12345" not in redact("key sk-abcdefgh12345")
    assert "j@d.com" not in redact("mail j@d.com")
    assert "abc" not in json.dumps(redact_obj({"a": ["token=abc"]}))
    rec = logging.LogRecord("studioos", logging.INFO, "", 0, "token=abc123 hi", None, None)
    assert "abc123" not in json.loads(JsonFormatter().format(rec))["msg"]


def test_models_validate():
    with pytest.raises(ValidationError):
        Task(id=1, project_id=1, title="")


def test_permissions():
    assert validate_permissions(["read_project", "read_project"]) == ["read_project"]
    for bad in ("purchase", "production_release", "approve_requests", "nonsense"):
        with pytest.raises(ValidationFailed):
            validate_permissions([bad])
    require_permission(["write_code"], AgentPermission.WRITE_CODE)
    with pytest.raises(Exception):
        require_permission([], AgentPermission.WRITE_CODE)


def test_health_checks(tmp_path, conn):
    s = Settings(db_path=tmp_path / "d.db", log_dir=tmp_path / "l", backup_dir=tmp_path / "b",
                 agents_dir=tmp_path / "no_agents")
    checks = {c.name: c for c in run_health_checks(s, conn)}
    assert checks["db:integrity"].ok and checks["db:schema_current"].ok and checks["db:foreign_keys"].ok
    assert not checks["agent_definitions"].ok
    assert not all_ok(list(checks.values()))
    assert checks["external_api_disabled"].ok
