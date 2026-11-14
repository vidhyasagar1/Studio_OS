"""WP3: audit integrity - boundary, checkpoints, anchors, truncation, sequence gaps, rollback, concurrency, populated migration."""
import json
import sqlite3
import threading

import pytest

from studioos.core import migrations
from studioos.core.database import connect, init_db, transaction
from studioos.core.exceptions import AuthenticationError, PermissionDenied
from studioos.governance.audit_manager import AuditManager
from tests.unit.test_migrations_upgrade import _migrate_to

DENIED = (PermissionDenied, AuthenticationError)


def many(audit, n=8, project_id=None):
    for i in range(n):
        audit.log("system:test", f"wp3.event{i}", "thing", str(i), details={"n": i}, project_id=project_id)


def drop_guards(conn, *names):
    for n in names:
        conn.execute(f"DROP TRIGGER IF EXISTS {n}")


def ids(conn):
    return [r[0] for r in conn.execute("SELECT id FROM audit_log ORDER BY id")]


# ------------------------------------------------------------------ boundary and database-level guards
def test_a_fresh_database_has_an_empty_legacy_boundary_and_refuses_unhashed_rows(tmp_path):
    conn = init_db(tmp_path / "a.db")
    a = AuditManager(conn)
    b = a.boundary()
    assert b["legacy_last_id"] == 0 and b["legacy_count"] == 0 and "not hashed" in b["note"]
    with pytest.raises(sqlite3.DatabaseError, match="must carry a chain hash"):
        conn.execute("INSERT INTO audit_log (at,actor,actor_type,category,action) VALUES ('t','x','user','c','forged')")
    for sql in ("UPDATE audit_chain_boundary SET legacy_last_id=99", "DELETE FROM audit_chain_boundary"):
        with pytest.raises(sqlite3.DatabaseError, match="permanent"):
            conn.execute(sql)
    many(a)
    assert a.verify_integrity()["ok"]


def test_a_populated_pre_chain_database_migrates_with_its_history_preserved_and_the_boundary_recorded(tmp_path):
    c = connect(tmp_path / "old.db")
    _migrate_to(c, 12, tmp_path, "to12")
    for i in range(5):                                                         # legacy rows: no hash columns exist yet
        c.execute("INSERT INTO audit_log (at,actor,actor_type,category,action,details) VALUES (?,?,?,?,?,?)",
                  (f"2026-01-0{i + 1}T00:00:00+00:00", "legacy-actor", "user", "c", f"old.event{i}", json.dumps({"i": i})))
    before = [dict(r) for r in c.execute("SELECT id,at,actor,action,details FROM audit_log ORDER BY id")]
    assert migrations.migrate(c)[-5:] == ["017_audit_integrity", "018_money_minor_units", "019_provider_activations", "020_director_plans_and_outcomes", "021_soft_delete"]
    a = AuditManager(c)
    b = a.boundary()
    assert b["legacy_last_id"] == 5 and b["legacy_count"] == 5
    assert [dict(r) for r in c.execute("SELECT id,at,actor,action,details FROM audit_log WHERE id<=5 ORDER BY id")] == before   # untouched
    assert all(r[0] == "" for r in c.execute("SELECT row_hash FROM audit_log WHERE id<=5"))                                   # not fabricated
    r = a.verify_integrity()
    assert r["ok"] and r["legacy_unchained"] == 5 and r["hashed"] == 0
    many(a, 3)
    r = a.verify_integrity()
    assert r["ok"] and r["hashed"] == 3 and ids(c)[5] == 6                                                                    # chain starts right after
    drop_guards(c, "audit_log_no_delete")
    c.execute("DELETE FROM audit_log WHERE id=6")                                                                             # first chained row
    r = a.verify_integrity()
    assert not r["ok"] and "sequence gap" in r["breaks"][0]["reason"]
    assert migrations.migrate(c) == []                                                                                         # idempotent


# ------------------------------------------------------------------ tamper detection
def test_modified_deleted_and_missing_rows_are_detected(tmp_path):
    conn = init_db(tmp_path / "t.db")
    a = AuditManager(conn)
    many(a, 8)
    drop_guards(conn, "audit_log_no_update", "audit_log_no_delete")
    conn.execute("UPDATE audit_log SET details='{\"n\": 99}' WHERE id=3")                       # modified
    r = a.verify_integrity()
    assert not r["ok"] and r["first_break"] == 3 and "content" in r["reason"]
    conn.execute("UPDATE audit_log SET details='{\"n\": 2}' WHERE id=3")
    assert a.verify_integrity()["ok"]
    conn.execute("DELETE FROM audit_log WHERE id=5")                                              # a missing sequence number
    r = a.verify_integrity()
    assert not r["ok"] and r["first_break"] == 6 and "event ids 5..5 are missing" in r["reason"] and r["break_count"] >= 1


def test_deleting_the_earliest_rows_is_detected(tmp_path):
    conn = init_db(tmp_path / "e.db")
    a = AuditManager(conn)
    many(a, 6)
    drop_guards(conn, "audit_log_no_delete")
    conn.execute("DELETE FROM audit_log WHERE id IN (1, 2)")
    r = a.verify_integrity()
    assert not r["ok"] and "ids 1..2 are missing" in r["reason"]


def test_reordered_events_are_detected(tmp_path):
    conn = init_db(tmp_path / "r.db")
    a = AuditManager(conn)
    many(a, 6)
    drop_guards(conn, "audit_log_no_update")
    r3, r4 = (conn.execute("SELECT prev_hash,row_hash FROM audit_log WHERE id=?", (i,)).fetchone() for i in (3, 4))
    conn.execute("UPDATE audit_log SET prev_hash=?, row_hash=? WHERE id=3", (r4["prev_hash"], r4["row_hash"]))
    conn.execute("UPDATE audit_log SET prev_hash=?, row_hash=? WHERE id=4", (r3["prev_hash"], r3["row_hash"]))
    r = a.verify_integrity()
    assert not r["ok"] and r["first_break"] == 3


def test_rows_injected_after_the_boundary_are_detected_even_without_the_database_guard(tmp_path):
    conn = init_db(tmp_path / "i.db")
    a = AuditManager(conn)
    many(a, 3)
    drop_guards(conn, "audit_log_require_hash")
    conn.execute("INSERT INTO audit_log (at,actor,actor_type,category,action) VALUES ('t','forged','user','c','injected')")
    r = a.verify_integrity()
    assert not r["ok"] and "unhashed row after the legacy boundary" in r["reason"]


# ------------------------------------------------------------------ checkpoints and truncation
def test_a_valid_signed_checkpoint_verifies_and_authorization_is_enforced(orch):
    o = orch
    for who in (o.people.operator, o.people.viewer, o.agent_principal("game_designer"), "Vidhya", None):
        with pytest.raises(DENIED):
            o.audit.create_checkpoint(who)
        with pytest.raises(DENIED):
            o.audit.export_anchor(who)
        with pytest.raises(DENIED):
            o.audit.verify_integrity_as(who)
    cp = o.audit.create_checkpoint(o.people.owner)
    assert cp["signed"] and len(cp["hmac"]) == 64 and cp["kind"] == "manual"
    r = o.audit.verify_integrity()
    assert r["ok"] and r["checkpoints"]["count"] >= 1 and r["checkpoints"]["signed"] >= 1 and r["checkpoints"]["invalid"] == []
    assert o.audit.verify_integrity_as(o.people.owner)["ok"]
    assert o.audit.create_checkpoint(o.identity.issue_system("backup"), "backup")["kind"] == "backup"
    with pytest.raises(DENIED):
        o.audit.create_checkpoint(o.identity.issue_system("scheduler"))                   # not an allowed component
    assert o.audit.query(action_prefix="audit.checkpoint_created") and o.audit.query(action_prefix="policy.audit.checkpoint", result="denied")


def test_newest_record_truncation_is_detected_by_a_checkpoint(orch):
    o = orch
    many(o.audit, 6)
    cp = o.audit.create_checkpoint(o.people.owner)
    many(o.audit, 2)
    assert o.audit.verify_integrity()["ok"]
    drop_guards(o.conn, "audit_log_no_delete")
    top = ids(o.conn)[-1]
    o.conn.execute("DELETE FROM audit_log WHERE id > ?", (cp["last_event_id"] - 1,))        # cut the log back before the checkpoint
    r = o.audit.verify_integrity()
    assert not r["ok"] and r["truncation_detected"] is True and "truncated" in r["reason"]
    assert ids(o.conn)[-1] < top


def test_invalid_checkpoints_are_detected(orch):
    o = orch
    cp = o.audit.create_checkpoint(o.people.owner)
    assert o.audit.verify_integrity()["ok"]
    drop_guards(o.conn, "audit_checkpoints_no_update")
    o.conn.execute("UPDATE audit_checkpoints SET chain_hash=? WHERE last_event_id=?", ("0" * 64, cp["last_event_id"]))
    r = o.audit.verify_integrity()
    assert not r["ok"] and r["checkpoints"]["invalid"] and "differs" in r["checkpoints"]["invalid"][0]["reason"]
    o.conn.execute("UPDATE audit_checkpoints SET chain_hash=? WHERE last_event_id=?", (cp["chain_hash"], cp["last_event_id"]))
    assert o.audit.verify_integrity()["ok"]
    o.conn.execute("UPDATE audit_checkpoints SET hmac=? WHERE last_event_id=?", ("f" * 64, cp["last_event_id"]))
    r = o.audit.verify_integrity()
    assert not r["ok"] and "signature is invalid" in r["checkpoints"]["invalid"][0]["reason"]


def test_checkpoint_rows_are_append_only(orch):
    orch.audit.create_checkpoint(orch.people.owner)
    for sql in ("UPDATE audit_checkpoints SET kind='auto'", "DELETE FROM audit_checkpoints"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            orch.conn.execute(sql)


def test_automatic_checkpoints_are_taken_every_n_events(tmp_path):
    conn = init_db(tmp_path / "auto.db")
    a = AuditManager(conn, anchor_key=b"k" * 32)
    a.CHECKPOINT_EVERY = 5
    many(a, 13)
    kinds = [r[0] for r in conn.execute("SELECT kind FROM audit_checkpoints")]
    assert len(kinds) >= 2 and set(kinds) == {"auto"}
    assert a.verify_integrity()["ok"]


# ------------------------------------------------------------------ exported anchors
def test_an_exported_anchor_proves_the_log_was_not_truncated_or_altered_later(orch):
    o = orch
    many(o.audit, 5)
    anchor = o.audit.export_anchor(o.people.owner)
    text = json.dumps(anchor)
    assert anchor["format"] == "studioos-audit-anchor/1" and anchor["signed"] and "key" not in text.lower().replace("keyword", "")
    many(o.audit, 4)
    assert o.audit.verify_against_anchor(anchor) == {"ok": True, "reason": "", "signature": "verified"}
    assert o.audit.verify_against_anchor(text)["ok"]                                        # JSON text works too
    forged = {**anchor, "hashed_count": anchor["hashed_count"] + 1}
    assert not o.audit.verify_against_anchor(forged)["ok"]                                    # signature covers the count
    assert not o.audit.verify_against_anchor({**anchor, "chain_hash": "1" * 64})["ok"]
    assert not o.audit.verify_against_anchor("not json")["ok"] and not o.audit.verify_against_anchor({"x": 1})["ok"]
    drop_guards(o.conn, "audit_log_no_delete")
    o.conn.execute("DELETE FROM audit_log WHERE id >= ?", (anchor["last_event_id"],))     # the newest rows vanish, checkpoints included
    o.conn.execute("DROP TRIGGER audit_checkpoints_no_delete")
    o.conn.execute("DELETE FROM audit_checkpoints")
    assert o.audit.verify_integrity()["ok"] is True                                         # inside the database nothing is detectable...
    r = o.audit.verify_against_anchor(anchor)                                               # ...but the off-machine anchor proves it
    assert not r["ok"] and r["truncated"] is True


# ------------------------------------------------------------------ rollback and concurrency
def test_a_rolled_back_transaction_leaves_no_audit_row_and_no_gap(tmp_path):
    conn = init_db(tmp_path / "rb.db")
    a = AuditManager(conn)
    many(a, 3)
    with pytest.raises(RuntimeError):
        with transaction(conn):
            a.log("system:test", "wp3.will_roll_back")
            raise RuntimeError("boom")
    assert not conn.execute("SELECT 1 FROM audit_log WHERE action='wp3.will_roll_back'").fetchone()
    a.log("system:test", "wp3.after")
    assert ids(conn) == [1, 2, 3, 4]                                                         # contiguous: the sequence was rolled back
    assert a.verify_integrity()["ok"]


def test_concurrent_writers_keep_one_valid_chain(tmp_path):
    path = tmp_path / "cc.db"
    init_db(path).close()
    errors = []

    def worker(n):
        try:
            c = connect(path)
            a = AuditManager(c)
            for i in range(30):
                a.log(f"system:w{n}", "wp3.concurrent", "thing", str(i))
            c.close()
        except Exception as e:                                                               # recorded, asserted below
            errors.append(repr(e))

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    c = connect(path)
    r = AuditManager(c).verify_integrity()
    assert r["ok"] and r["hashed"] == 120 and ids(c) == list(range(1, 121))
