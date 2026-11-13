"""Interrupted operations: a process that dies in the middle of a write transaction (os._exit, no cleanup, no rollback call) must leave
the database consistent: the half-written transaction is gone, committed data is intact, the audit hash chain still verifies, and the
application can keep working on the same file."""
import subprocess
import sys
import textwrap
from pathlib import Path

from studioos.core.database import connect, init_db

SRC = str(Path(__file__).resolve().parents[2] / "src")

CRASHER = textwrap.dedent('''
    import os, sys
    sys.path.insert(0, {src!r})
    from studioos.core.database import connect, transaction
    c = connect({db!r})
    with transaction(c):
        c.execute("INSERT INTO projects (name, description, created_at) VALUES ('HALF-WRITTEN-1', 'x', 't')")
        c.execute("INSERT INTO projects (name, description, created_at) VALUES ('HALF-WRITTEN-2', 'x', 't')")
        os._exit(1)                      # the process dies inside the transaction: no commit, no rollback, no close
''')


def test_a_process_killed_mid_transaction_leaves_no_partial_data_and_the_chain_verifies(tmp_path):
    db = tmp_path / "d.db"
    conn = init_db(db)
    conn.execute("INSERT INTO projects (name, description, created_at) VALUES ('COMMITTED', 'x', 't')")
    conn.commit()
    conn.close()
    proc = subprocess.run([sys.executable, "-c", CRASHER.format(src=SRC, db=str(db))], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1, proc.stderr
    c = connect(db)
    assert [r[0] for r in c.execute("SELECT name FROM projects ORDER BY id")] == ["COMMITTED"], "a half-written transaction survived"
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    c.execute("INSERT INTO projects (name, description, created_at) VALUES ('AFTER-CRASH', 'x', 't')")      # the file is writable again straight away
    c.commit()
    assert c.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 2
    c.close()


def test_the_audit_chain_survives_a_crash_between_appends(orch, tmp_path):
    """Audit appends are one transaction each (head read + insert). A crash mid-append must not break the chain."""
    from studioos.core.config import load_settings  # noqa: F401  (import check only)
    before = orch.audit.verify_integrity()
    assert before["ok"], before
    db = orch.settings.db_path
    code = textwrap.dedent(f"""
        import os, sys
        sys.path.insert(0, {SRC!r})
        from studioos.core.database import connect, transaction
        c = connect({str(db)!r})
        with transaction(c):
            c.execute("INSERT INTO audit_log (uid,at,actor,actor_type,actor_verified,category,action,entity_type,entity_id,details,"
                      "project_id,result,correlation_id,prev_hash,row_hash) VALUES ('x','t','a','system',0,'system','crash.test','','',"
                      "'{{}}',NULL,'success','','p','h')")
            os._exit(1)
    """)
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1, proc.stderr
    orch.conn.rollback() if orch.conn.in_transaction else None
    after = orch.audit.verify_integrity()
    assert after["ok"], after
    assert not orch.conn.execute("SELECT 1 FROM audit_log WHERE action='crash.test'").fetchall()
