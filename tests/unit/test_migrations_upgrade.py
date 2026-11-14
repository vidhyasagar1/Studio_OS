"""Upgrade-path tests: a populated Phase 1.1 (schema 6) database must upgrade to the latest schema intact."""
import sqlite3

import pytest

from studioos.core import migrations
from studioos.core.database import connect
from studioos.core.exceptions import StudioOSError


def _migrate_to(c, version, tmp_path, name="stage"):
    work = tmp_path / name
    work.mkdir(exist_ok=True)
    for f in migrations.discover():
        if int(f.stem[:3]) <= version:
            (work / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    migrations.migrate(c, work)
    return work


@pytest.fixture
def v6(tmp_path):
    c = connect(tmp_path / "v6.db")
    _migrate_to(c, 6, tmp_path)
    assert migrations.current_version(c) == 6
    now = "2026-01-01T00:00:00+00:00"
    c.execute("INSERT INTO operators (name,role,kdf,salt,pw_hash,created_by,created_at) VALUES "
              "('Alice Approver','approver','k',x'00',x'00','t',?)", (now,))
    c.execute("INSERT INTO projects (name,created_at) VALUES ('P',?)", (now,))
    c.execute("INSERT INTO agents (id,name,department,role,mission,version,status,definition,updated_at) "
              "VALUES ('qa_engineer','QA','Quality','r','m','1.0.0','active','{}',?)", (now,))
    c.execute("INSERT INTO approvals (category,subject,requested_by,created_at,expires_at,project_id,max_amount,currency) "
              "VALUES ('purchase','pack','agent:x',?,'2999-01-01T00:00:00+00:00',1,50,'USD')", (now,))
    c.execute("UPDATE approvals SET status='approved', decided_by='Alice Approver', consumed=1, decided_at=? WHERE id=1", (now,))
    c.execute("INSERT INTO approvals (category,subject,requested_by,created_at,expires_at) "
              "VALUES ('external_publish','post','agent:y',?,'2999-01-01T00:00:00+00:00')", (now,))
    c.execute("INSERT INTO budget_allocations (project_id,amount,currency,approved_by,created_at) VALUES (1,100,'USD','Alice Approver',?)", (now,))
    c.execute("UPDATE projects SET approved_budget=100 WHERE id=1")
    c.execute("INSERT INTO budget_entries (project_id,kind,category,amount,currency,reference,approval_id,recorded_by,created_at) "
              "VALUES (1,'actual','asset',20,'USD','INV-1',1,'Alice Approver',?)", (now,))
    c.execute("INSERT INTO tasks (project_id,title,status,approval_category,created_at,updated_at) "
              "VALUES (1,'Gated','assigned','external_publish',?,?)", (now, now))
    c.execute("INSERT INTO memory_entries (scope,category,key,content,trust,created_at,updated_at) VALUES "
              "('studio','policy','a','x','human',?,?)", (now, now))
    c.execute("INSERT INTO memory_entries (scope,project_id,category,key,content,trust,created_at,updated_at) VALUES "
              "('project',1,'quest','b','y','ai_unverified',?,?)", (now, now))
    return c


def test_upgrade_preserves_data_and_foreign_keys(v6):
    applied = migrations.migrate(v6)
    assert applied == ["007_workforce", "008_orchestration", "009_governance_ii", "010_memory_ii", "011_production",
                       "012_project_access", "013_security_ops", "014_money_guards", "015_provider_permissions", "016_audit_query_indexes", "017_audit_integrity", "018_money_minor_units", "019_provider_activations", "020_director_plans_and_outcomes", "021_soft_delete"]
    assert migrations.current_version(v6) == migrations.latest_version() == 21
    assert v6.execute("PRAGMA foreign_key_check").fetchall() == []
    assert v6.execute("PRAGMA foreign_keys").fetchone()[0] == 1              # re-enabled after the rebuild
    assert v6.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    ap = v6.execute("SELECT * FROM approvals WHERE id=1").fetchone()
    assert (ap["status"], ap["decided_by"], ap["consumed"], ap["max_amount_minor"], ap["risk"]) == (
        "approved", "Alice Approver", 1, 5000, "medium")
    assert v6.execute("SELECT risk FROM approvals WHERE id=2").fetchone()[0] == "critical"
    e = v6.execute("SELECT * FROM budget_entries").fetchone()
    assert (e["amount_minor"], e["reference"], e["approval_id"], e["reservation_id"]) == (2000, "INV-1", 1, None)
    assert v6.execute("SELECT lifecycle_state FROM agents").fetchone()[0] == "ready"
    assert v6.execute("SELECT trust, verification_status FROM memory_entries ORDER BY id").fetchall()[0][:] == ("human", "human_reviewed")
    assert v6.execute("SELECT verification_status FROM memory_entries WHERE id=2").fetchone()[0] == "agent_generated"
    assert v6.execute("SELECT COUNT(*) FROM memory_fts WHERE memory_fts MATCH 'y'").fetchone()[0] == 1


def test_triggers_survive_the_rebuild(v6):
    migrations.migrate(v6)
    for sql, msg in (
        ("UPDATE budget_entries SET amount_minor=1", "append-only"),
        ("DELETE FROM budget_entries", "append-only"),
        ("INSERT INTO budget_entries (project_id,kind,amount_minor,created_at) VALUES (1,'actual',500,'t')", "needs a positive"),
        ("UPDATE approvals SET subject='changed' WHERE id=1", "immutable"),
        ("UPDATE approvals SET status='rejected' WHERE id=1", "final"),
        ("UPDATE approvals SET decided_by='Mallory' WHERE id=1", "recorded decision"),
        ("DELETE FROM approvals", "cannot be deleted"),
        ("UPDATE approvals SET status='approved', decided_by='agent:x' WHERE id=2", "authorized operator"),
        ("UPDATE tasks SET approval_category=NULL WHERE id=1", "protected"),
        ("UPDATE tasks SET status='in_progress' WHERE id=1", "cannot start"),
        ("INSERT INTO approvals (category,subject,status,requested_by,created_at,expires_at) VALUES ('purchase','x','approved','a','t','t')", "created pending"),
    ):
        with pytest.raises(sqlite3.DatabaseError, match=msg):
            v6.execute(sql)
    # the valid-gate trigger was dropped and recreated: it must still validate gate_approval_id
    with pytest.raises(sqlite3.DatabaseError, match="valid, consumed approval"):
        v6.execute("UPDATE tasks SET gate_approval_id=2 WHERE id=1")


def test_new_categories_are_now_allowed_by_the_schema(v6):
    migrations.migrate(v6)
    v6.execute("INSERT INTO approvals (category,subject,requested_by,created_at,expires_at) "
               "VALUES ('external_api_activation','enable','agent:z','t','2999')")
    v6.execute("INSERT INTO budget_entries (project_id,kind,category,amount_minor,created_at) VALUES (1,'planned','ai_services',500,'t')")


def test_failed_rebuild_rolls_back_completely_and_restores_foreign_keys(v6, tmp_path):
    """A broken fk-off migration must leave the database untouched and foreign keys ON."""
    work = _migrate_to(v6, 8, tmp_path, "to8")
    (work / "009_broken.sql").write_text(
        "-- migration: foreign_keys=off\n"
        "CREATE TABLE tmp_x (id INTEGER);\n"
        "DELETE FROM projects;\n"                                    # orphans tasks/approvals -> FK violations
        "INSERT INTO tmp_x VALUES (1);\n", encoding="utf-8")
    with pytest.raises(StudioOSError, match="foreign key violation"):
        migrations.migrate(v6, work)
    assert v6.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert v6.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1          # DELETE rolled back
    assert v6.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='tmp_x'").fetchone()[0] == 0
    assert "009_broken" not in migrations.applied_versions(v6)
    assert migrations.current_version(v6) == 8
