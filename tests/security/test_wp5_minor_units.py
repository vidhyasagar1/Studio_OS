"""WP5: native integer minor-unit storage - currency precision, exactness end to end, populated migration, abort and rollback."""
import sqlite3

import pytest

from studioos.core import migrations
from studioos.core.database import connect, init_db
from studioos.core.exceptions import ApprovalRequired, BudgetError, ValidationFailed
from studioos.core.models import ActionCategory as AC, BudgetCategory as BC
from studioos.core.money import EXPONENTS, from_minor, to_minor
from tests.security.test_budget_controls import spend_approval
from tests.unit.test_migrations_upgrade import _migrate_to

NOW = "2026-01-01T00:00:00+00:00"
FAR = "2999-01-01T00:00:00+00:00"


# ------------------------------------------------------------------ the precision table
def test_the_database_precision_table_equals_the_python_table(tmp_path):
    c = init_db(tmp_path / "x.db")
    assert {r[0]: r[1] for r in c.execute("SELECT currency, exponent FROM currency_exponents")} == EXPONENTS
    for sql in ("UPDATE currency_exponents SET exponent=2 WHERE currency='JPY'", "DELETE FROM currency_exponents"):
        with pytest.raises(sqlite3.DatabaseError, match="fixed"):
            c.execute(sql)


@pytest.mark.parametrize("currency,amount,minor", [("USD", "12.34", 1234), ("EUR", 0.07, 7), ("JPY", 500, 500), ("JPY", "1", 1), ("JPY", 400.0, 400), ("USD", "1.50", 150),
                                                   ("KWD", "1.234", 1234), ("KWD", 2, 2000), ("USD", 0.1, 10)])
def test_conversion_follows_the_currency_and_is_exact(currency, amount, minor):
    assert to_minor(amount, currency) == minor
    assert from_minor(minor, currency) == from_minor(to_minor(amount, currency), currency)


@pytest.mark.parametrize("currency,amount", [("USD", "1.005"), ("JPY", "1.5"), ("JPY", 0.5), ("KWD", "1.2345"), ("USD", -1),
                                             ("USD", 0), ("XXX", 1), ("USD", float("nan")), ("USD", 10_000_001)])
def test_amounts_the_currency_cannot_represent_are_refused_never_rounded(currency, amount):
    with pytest.raises(ValidationFailed):
        to_minor(amount, currency)


# ------------------------------------------------------------------ end to end through the services
@pytest.fixture
def jpy(orch):
    proj = orch.tasks.create_project("Tokyo")
    orch.budget.set_approved_budget(proj.id, 1000, orch.people.owner, currency="JPY")
    return orch, proj


def test_a_zero_decimal_currency_works_end_to_end_and_refuses_fractions(jpy):
    o, p = jpy
    ap = spend_approval(o, p.id, 400, currency="JPY")
    r = o.budget.reserve(p.id, 400, "JPY", BC.ASSET, "jpy-1", ap, o.people.approver)
    assert r.amount == 400 and r.amount_minor == 400
    with pytest.raises(BudgetError, match="at most 0 decimal"):
        o.budget.reserve(p.id, 0.5, "JPY", BC.ASSET, "jpy-frac", spend_approval(o, p.id, 1, currency="JPY"), o.people.approver)
    with pytest.raises(BudgetError, match="exceed the approved budget"):
        o.budget.reserve(p.id, 601, "JPY", BC.ASSET, "jpy-2", spend_approval(o, p.id, 601, currency="JPY"), o.people.approver)
    s = o.budget.summary(p.id)
    assert (s.approved, s.reserved, s.available, s.currency) == (1000.0, 400.0, 600.0, "JPY")
    assert o.conn.execute("SELECT amount_minor FROM budget_reservations").fetchone()[0] == 400
    assert o.tasks.get_project(p.id).approved_budget == 1000.0 and o.tasks.get_project(p.id).approved_budget_minor == 1000


def test_a_three_decimal_currency_keeps_every_fils(orch):
    p = orch.tasks.create_project("Kuwait")
    orch.budget.set_approved_budget(p.id, "10.001", orch.people.owner, currency="KWD")
    assert orch.conn.execute("SELECT amount_minor FROM budget_allocations").fetchone()[0] == 10001
    for i in range(3):
        orch.budget.reserve(p.id, "3.333", "KWD", BC.ASSET, f"k{i}", spend_approval(orch, p.id, "3.333", currency="KWD"),
                            orch.people.approver)
    s = orch.budget.summary(p.id)
    assert s.reserved == 9.999 and s.available == 0.002                       # exact: 3 x 3.333 and 10.001 - 9.999
    with pytest.raises(BudgetError, match="exceed"):
        orch.budget.reserve(p.id, "0.003", "KWD", BC.ASSET, "k-over", spend_approval(orch, p.id, "0.003", currency="KWD"),
                            orch.people.approver)
    orch.budget.reserve(p.id, "0.002", "KWD", BC.ASSET, "k-last", spend_approval(orch, p.id, "0.002", currency="KWD"), orch.people.approver)
    assert orch.budget.summary(p.id).available == 0.0


def test_a_two_decimal_approval_cannot_cover_a_larger_amount_by_a_rounding_hair(orch):
    p = orch.tasks.create_project("Hair")
    orch.budget.set_approved_budget(p.id, 100, orch.people.owner)
    ap = spend_approval(orch, p.id, "0.10")
    with pytest.raises(ApprovalRequired, match="exceeds what approval"):
        orch.budget.reserve(p.id, "0.11", "USD", BC.ASSET, "h", ap, orch.people.approver)
    with pytest.raises(ValidationFailed):
        spend_approval(orch, p.id, "0.105")                                      # the approval itself refuses a third decimal
    assert orch.approvals.get(ap.id if hasattr(ap, "id") else ap).max_amount_minor == 10


def test_a_failed_budget_operation_leaves_no_partial_money(jpy):
    o, p = jpy
    before = tuple(o.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                   for t in ("budget_reservations", "budget_entries", "budget_allocations", "budget_category_limits"))
    with pytest.raises(BudgetError):
        o.budget.set_category_limit(p.id, BC.ASSET, 1000.5, o.people.owner)
    with pytest.raises(BudgetError):
        o.budget.add_planned(p.id, 10.25, BC.ASSET, currency="JPY")
    assert before == tuple(o.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                           for t in ("budget_reservations", "budget_entries", "budget_allocations", "budget_category_limits"))


def test_no_money_column_is_floating_point_any_more(tmp_path):
    c = init_db(tmp_path / "m.db")
    cols = {(t, r[1]): r[2] for t in ("budget_entries", "budget_reservations", "budget_allocations", "budget_category_limits",
                                      "approvals", "projects") for r in c.execute(f"PRAGMA table_info({t})")}
    for key in [k for k in cols if k[1] in ("amount", "max_amount", "approved_budget")]:
        pytest.fail(f"float money column still present: {key}")
    for t, col in (("budget_entries", "amount_minor"), ("budget_reservations", "amount_minor"), ("budget_allocations", "amount_minor"),
                   ("budget_category_limits", "amount_minor"), ("approvals", "max_amount_minor"), ("projects", "approved_budget_minor")):
        assert cols[(t, col)] == "INTEGER"


# ------------------------------------------------------------------ populated migration
def _v17(tmp_path, name="v17.db"):
    c = connect(tmp_path / name)
    _migrate_to(c, 17, tmp_path, name + "-stage")
    assert migrations.current_version(c) == 17
    c.execute("INSERT INTO projects (name,created_at) VALUES ('Old',?)", (NOW,))
    c.execute("INSERT INTO projects (name,created_at) VALUES ('Tokyo',?)", (NOW,))
    return c


def _populate(c):
    ex = c.execute
    ex("INSERT INTO approvals (category,subject,requested_by,created_at,expires_at,project_id,max_amount,currency) "
       "VALUES ('purchase','a','agent:x',?,?,1,50.25,'USD')", (NOW, FAR))
    ex("INSERT INTO approvals (category,subject,requested_by,created_at,expires_at,project_id,max_amount,currency) "
       "VALUES ('purchase','b','agent:x',?,?,2,20000,'JPY')", (NOW, FAR))
    ex("INSERT INTO approvals (category,subject,requested_by,created_at,expires_at) VALUES ('destructive_op','c','agent:x',?,?)", (NOW, FAR))
    for pid, amt, cur in ((1, 1000.10, "USD"), (1, 1500.20, "USD"), (2, 50000, "JPY")):
        ex("INSERT INTO budget_allocations (project_id,amount,currency,approved_by,note,created_at) VALUES (?,?,?,?,?,?)",
           (pid, amt, cur, "Vidhya", "", NOW))
    ex("UPDATE projects SET approved_budget=1500.20 WHERE id=1")
    ex("UPDATE projects SET approved_budget=50000 WHERE id=2")
    ex("INSERT INTO budget_category_limits (project_id,category,amount,currency,set_by,note,created_at) VALUES (1,'asset',300.30,'USD','v','',?)", (NOW,))
    ex("INSERT INTO budget_category_limits (project_id,category,amount,currency,set_by,note,created_at) VALUES (2,'asset',10000,'JPY','v','',?)", (NOW,))
    ex("INSERT INTO budget_reservations (project_id,category,amount,currency,reference,approval_id,reserved_by,note,created_at) "
       "VALUES (1,'asset',20.10,'USD','R1',1,'v','',?)", (NOW,))
    ex("INSERT INTO budget_entries (project_id,kind,category,amount,currency,reference,description,recorded_by,created_at) "
       "VALUES (1,'planned','asset',0.30,'USD','','','x',?)", (NOW,))
    ex("INSERT INTO budget_entries (project_id,kind,category,amount,currency,reference,description,approval_id,recorded_by,created_at) "
       "VALUES (1,'actual','asset',10.07,'USD','INV1','',1,'x',?)", (NOW,))
    ex("INSERT INTO budget_entries (project_id,kind,category,amount,currency,reference,description,approval_id,recorded_by,created_at) "
       "VALUES (2,'actual','asset',1234,'JPY','INV2','',2,'x',?)", (NOW,))
    ex("INSERT INTO budget_rejections (project_id,amount,currency,category,reference,reason,attempted_by,at) "
       "VALUES (1,99999.5,'USD','asset','BIG','too big','agent:x',?)", (NOW,))


def test_a_populated_schema_17_database_converts_exactly_with_totals_compared_and_everything_else_intact(tmp_path):
    c = _v17(tmp_path)
    _populate(c)
    before = {
        "alloc": [(r[0], r[1], r[2]) for r in c.execute("SELECT id, ROUND(amount*100), currency FROM budget_allocations ORDER BY id")],
        "ent": [(r[0], r[1], r[2]) for r in c.execute("SELECT id, ROUND(amount*100), kind FROM budget_entries ORDER BY id")],
        "ids": {t: [r[0] for r in c.execute(f"SELECT id FROM {t} ORDER BY id")]
                for t in ("budget_entries", "budget_reservations", "budget_allocations", "budget_category_limits", "approvals",
                          "budget_rejections", "projects")},
    }
    assert migrations.migrate(c) == ["018_money_minor_units", "019_provider_activations", "020_director_plans_and_outcomes", "021_soft_delete"]
    # exact values
    assert [r[0] for r in c.execute("SELECT amount_minor FROM budget_allocations ORDER BY id")] == [100010, 150020, 50000]
    assert [r[0] for r in c.execute("SELECT amount_minor FROM budget_entries ORDER BY id")] == [30, 1007, 1234]
    assert c.execute("SELECT amount_minor FROM budget_reservations").fetchone()[0] == 2010
    assert [r[0] for r in c.execute("SELECT amount_minor FROM budget_category_limits ORDER BY id")] == [30030, 10000]
    assert [r[0] for r in c.execute("SELECT max_amount_minor FROM approvals ORDER BY id")] == [5025, 20000, None]
    assert [r[0] for r in c.execute("SELECT approved_budget_minor FROM projects ORDER BY id")] == [150020, 50000]
    assert c.execute("SELECT attempted_amount FROM budget_rejections").fetchone()[0] == "99999.5"
    # records preserved: same ids, same counts, original ids and order
    for t, ids in before["ids"].items():
        assert [r[0] for r in c.execute(f"SELECT id FROM {t} ORDER BY id")] == ids, t
    # totals compared before/after and recorded permanently
    log = {(r["table_name"], r["column_name"]): dict(r) for r in c.execute("SELECT * FROM money_migration_log")}
    assert set(log) == {("budget_allocations", "amount"), ("budget_entries", "amount"), ("budget_reservations", "amount"),
                        ("budget_category_limits", "amount"), ("approvals", "max_amount"), ("projects", "approved_budget")}
    assert all(r["rows_before"] == r["rows_after"] and r["expected_minor"] == r["total_after_minor"] and r["method"] for r in log.values())
    assert log[("budget_entries", "amount")]["rows_before"] == 3 and log[("budget_entries", "amount")]["total_after_minor"] == 30 + 1007 + 1234
    with pytest.raises(sqlite3.DatabaseError, match="permanent"):
        c.execute("DELETE FROM money_migration_log")
    # constraints and keys
    assert c.execute("PRAGMA foreign_key_check").fetchall() == [] and c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    for sql, msg in (("UPDATE budget_entries SET amount_minor=1", "append-only"), ("DELETE FROM budget_allocations", "append-only"),
                     ("UPDATE budget_reservations SET amount_minor=1", "cannot be altered"),
                     ("UPDATE projects SET approved_budget_minor=7 WHERE id=1", "recorded allocation"),
                     ("UPDATE approvals SET max_amount_minor=1 WHERE id=1", "immutable")):
        with pytest.raises(sqlite3.DatabaseError, match=msg):
            c.execute(sql)
    assert migrations.migrate(c) == []


def test_the_converted_database_works_through_the_services(tmp_path):
    """Open the migrated database with the real orchestrator wiring: totals read back exactly and new spending is checked."""
    from studioos.governance.approval_manager import ApprovalManager
    from studioos.governance.budget_manager import BudgetManager
    from studioos.tasks.task_manager import TaskManager
    c = _v17(tmp_path, "svc.db")
    _populate(c)
    migrations.migrate(c)
    from studioos.agents.registry import AgentRegistry
    tasks = TaskManager(c, AgentRegistry(c))
    s = BudgetManager(c, tasks, ApprovalManager(c)).summary(1)
    assert (s.approved, s.reserved, s.actual, s.planned, s.allocated) == (1500.2, 20.1, 10.07, 0.3, 300.3)
    assert round(s.available, 2) == round(1500.2 - 10.07 - 20.1, 2)
    j = BudgetManager(c, tasks, ApprovalManager(c)).summary(2)
    assert (j.approved, j.actual, j.currency) == (50000.0, 1234.0, "JPY")
    assert tasks.get_project(1).approved_budget == 1500.2


def test_an_unsupported_currency_aborts_the_whole_migration_and_changes_nothing(tmp_path):
    c = _v17(tmp_path, "bad.db")
    _populate(c)
    c.execute("INSERT INTO budget_allocations (project_id,amount,currency,approved_by,note,created_at) VALUES (1,5,'XYZ','v','',?)", (NOW,))
    snapshot = [tuple(r) for r in c.execute("SELECT id,amount,currency FROM budget_allocations ORDER BY id")]
    with pytest.raises(Exception):
        migrations.migrate(c)
    assert migrations.current_version(c) == 17
    assert [tuple(r) for r in c.execute("SELECT id,amount,currency FROM budget_allocations ORDER BY id")] == snapshot
    assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name IN ('currency_exponents','money_migration_log')").fetchone()[0] == 0
    assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_an_empty_database_migrates_with_a_zero_row_conversion_record(tmp_path):
    c = init_db(tmp_path / "empty.db")
    rows = c.execute("SELECT rows_before, rows_after, expected_minor, total_after_minor FROM money_migration_log").fetchall()
    assert len(rows) == 6 and all(tuple(r) == (0, 0, 0, 0) for r in rows)
