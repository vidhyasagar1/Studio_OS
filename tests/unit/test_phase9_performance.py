"""Phase 9: query-plan guards for the audit log (measured: a plan without a temporary sort is ~5x faster on 26k rows).
Plans, not timings, are asserted so the test is not flaky."""
import pytest

from studioos.core.database import init_db
from studioos.governance.audit_manager import AuditManager

QUERIES = {
    "actor": ("SELECT * FROM audit_log WHERE actor=? ORDER BY id DESC LIMIT 200", ("system:t",), "idx_audit_actor_id"),
    "project": ("SELECT * FROM audit_log WHERE project_id=? ORDER BY id DESC LIMIT 200", (1,), "idx_audit_project_id"),
    "result": ("SELECT * FROM audit_log WHERE result=? ORDER BY id DESC LIMIT 200", ("denied",), "idx_audit_result_id"),
    "action": ("SELECT * FROM audit_log WHERE action=? ORDER BY id DESC LIMIT 200", ("t.event",), "idx_audit_action_id"),
}


@pytest.fixture
def audit(tmp_path):
    conn = init_db(tmp_path / "perf.db")
    a = AuditManager(conn)
    for i in range(300):
        a.log("system:t", "t.event", "thing", str(i), project_id=1 + i % 3, result="denied" if i % 5 == 0 else "success")
    return a, conn


@pytest.mark.parametrize("name", sorted(QUERIES))
def test_audit_filters_use_an_index_that_already_returns_rows_in_id_order(audit, name):
    a, conn = audit
    sql, args, index = QUERIES[name]
    plan = " | ".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, args))
    assert index in plan and "TEMP B-TREE" not in plan, plan


def test_query_returns_newest_first_with_every_filter_and_a_single_statement(audit):
    a, conn = audit
    statements = []
    conn.set_trace_callback(statements.append)
    rows = a.query(actor="system:t", limit=50)
    conn.set_trace_callback(None)
    assert [r.id for r in rows] == sorted((r.id for r in rows), reverse=True) and len(rows) == 50
    assert len([s for s in statements if s.lstrip().upper().startswith("SELECT")]) == 1       # no per-row fetch (N+1)
    assert {r.result for r in a.query(result="denied", limit=500)} == {"denied"}
    assert {r.project_id for r in a.query(project_id=2, limit=500)} == {2}
    assert len(a.query(action_prefix="t.", limit=1000)) == 300 and a.query(limit=0)[0].id == max(r.id for r in a.query(limit=500))
