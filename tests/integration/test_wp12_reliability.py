"""WP12: performance and reliability. Thresholds are deliberately generous (about 10-20x the numbers measured on the development
machine, see docs/PERFORMANCE.md): they catch pathological behaviour (quadratic regexes, lost writes, overspending under a race, a
database corrupted by a hard kill), not small slowdowns."""
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from studioos.core.config import Settings
from studioos.core.database import connect, init_db
from studioos.core.exceptions import BudgetError
from studioos.core.models import ActionCategory as AC, BudgetCategory as BC
from studioos.integrations.unity.csharp import ingest_compiler_log, parse_source
from studioos.studio.orchestrator import StudioOrchestrator
from tests.conftest import AGENTS_DIR, PASSPHRASE, make_people


def timed(fn):
    t0 = time.perf_counter()
    out = fn()
    return out, time.perf_counter() - t0


# ------------------------------------------------------------------ hostile and large logs / sources
def test_crafted_compiler_logs_are_ingested_in_linear_time():
    """Regression: the diagnostic pattern used to be quadratic; a 10 MB log of near-matches took ~170 s (now ~0.4 s)."""
    cases = {"near matches": ("a" * 5000 + ".cs(1,2): error ") * 2000, "one huge line": "x" * 10_000_000,
             "dot-cs tokens": ".cs(1,2): error " * 600_000, "parens": "(" * 3_000_000}
    for name, text in cases.items():
        _, dt = timed(lambda: ingest_compiler_log(text))
        assert dt < 15, f"{name}: {dt:.1f}s"


def test_the_log_pattern_still_finds_real_diagnostics_in_every_usual_position():
    log = ("Assets\\Scripts\\A.cs(12,34): error CS1525: Invalid expression term ';'\n"
           "   Assets/Scripts/B.cs(3,4): warning CS0168: The variable 'x' is declared but never used\n"
           "[12:00:01] Assets\\C.cs(1,1): error CS0246: The type or namespace name 'Foo' could not be found\n"
           "not a diagnostic.cs(1,2) without the rest\n")
    r = ingest_compiler_log(log)
    assert r["error_count"] == 2 and r["warning_count"] == 1
    assert {e["code"] for e in r["errors"]} == {"CS1525", "CS0246"} and r["by_category"]["errors"] == {"syntax": 1, "missing_reference": 1}
    assert r["errors"][0]["file"] == "Assets\\Scripts\\A.cs" and r["errors"][0]["line"] == "12"


def test_a_large_real_looking_log_is_ingested_quickly():
    line = "Assets\\Scripts\\Runtime\\P{n}.cs(12,34): error CS1525: Invalid expression term ';'\n"
    filler = "Some ordinary Unity log line with (parentheses), numbers 123,456 and colons : here\n"
    big = "".join(line.format(n=i) if i % 50 == 0 else filler for i in range(150_000))
    r, dt = timed(lambda: ingest_compiler_log(big))
    assert r["error_count"] == 3000 and len(r["errors"]) == 500 and dt < 15, f"{dt:.1f}s"          # capped list, full count


@pytest.mark.parametrize("name,src", [("brackets", "[" * 400_000), ("spaces", " " * 900_000 + "class A {}"),
                                       ("public repeats", "public " * 120_000 + "class A {}"), ("braces", "{" * 500_000),
                                       ("quotes", '"' * 900_000), ("angle", "class A<" * 100_000), ("bases", "class A : " + "B, " * 250_000),
                                       ("attributes", "[A]" * 250_000 + "class X {}"), ("methods", "void f(" * 120_000),
                                       ("fields", "public int a" * 90_000), ("parens", "foo(" * 200_000 + ")" * 200_000)])
def test_the_csharp_inspector_survives_hostile_sources(name, src):
    _, dt = timed(lambda: parse_source(src))
    assert dt < 10, f"{name}: {dt:.1f}s"


# ------------------------------------------------------------------ scale of the core services
@pytest.fixture
def file_orch(tmp_path):
    s = Settings(db_path=tmp_path / "w.db", agents_dir=AGENTS_DIR, reports_dir=tmp_path / "r", backup_dir=tmp_path / "bk", log_dir=tmp_path / "l")
    o = StudioOrchestrator(init_db(s.db_path), s)
    o.bootstrap()
    o.people = make_people(o.identity)
    o.settings_ = s
    yield o
    o.close()


def test_projects_with_hundreds_of_tasks_runs_and_events_stay_fast(file_orch):
    o = file_orch
    op = o.people.operator
    p = o.projects.create_project("Scale", "", op)
    _, dt = timed(lambda: [o.workflows.initialize("GAME_PRODUCTION", p.id, op, "planning_only") for _ in range(10)])
    assert dt < 30, f"10 runs: {dt:.1f}s"
    _, dt = timed(lambda: [o.tasks.create_task(p.id, f"T{i}", acceptance_criteria=["x"], actor=op) for i in range(400)])
    assert dt < 60, f"400 tasks: {dt:.1f}s"
    view = o.tasks.for_component("perf")
    ts, dt = timed(lambda: view.list_tasks(project_id=p.id))
    assert len(ts) == 530 and dt < 5
    for fn in (lambda: o.director.monitor(p.id), lambda: o.scheduler.preview(p.id, limit=50, principal=op),
               lambda: [o.workflows.progress(r.id) for r in o.workflows.list_runs(p.id)]):
        _, dt = timed(fn)
        assert dt < 10
    for i in range(2000):
        o.audit.log("system:perf", "perf.event", "thing", str(i))
    r, dt = timed(lambda: o.audit.verify_integrity())
    assert r["ok"] and dt < 10, f"verify: {dt:.1f}s"
    _, dt = timed(lambda: o.audit.query(action_prefix="perf.", limit=100))
    assert dt < 2


# ------------------------------------------------------------------ concurrency
def test_many_threads_on_one_orchestrator_lose_no_writes_and_keep_the_audit_chain_valid(file_orch):
    o = file_orch
    op = o.people.operator
    p = o.projects.create_project("Threads", "", op)
    errors, created = [], []

    def worker(n):
        try:
            for i in range(20):
                t = o.tasks.create_task(p.id, f"W{n}-{i}", acceptance_criteria=["x"], actor=op)
                o.tasks.add_comment(t.id, f"note {n}-{i}", op)
                created.append(t.id)
        except Exception as e:                                                  # any error is a failure
            errors.append(repr(e))
    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join(timeout=120) for t in threads]
    assert not errors, errors[:3]
    assert len(created) == 160 == len(set(created))
    assert o.conn.execute("SELECT COUNT(*) FROM tasks WHERE project_id=?", (p.id,)).fetchone()[0] == 160
    assert o.conn.execute("SELECT COUNT(*) FROM task_comments").fetchone()[0] == 160
    assert o.audit.verify_integrity()["ok"]


def test_two_processes_worth_of_connections_cannot_overspend_a_budget_together(file_orch):
    """Two orchestrators (two SQLite connections to one file, like the dashboard and the CLI) race to reserve funds; the budget holds."""
    o1 = file_orch
    o2 = StudioOrchestrator(connect(o1.settings_.db_path), o1.settings_)
    try:
        op = o1.people.operator
        p = o1.projects.create_project("Race", "", op)
        o1.access.add_member(p.id, "Alice Approver", "admin", op)
        o1.access.add_member(p.id, o1.people.owner.id, "admin", op)
        o1.budget.set_approved_budget(p.id, 100, o1.people.approver)
        approvals = []
        for i in range(30):
            a = o1.approvals.request(AC.PURCHASE, f"asset {i}", "agent:asset_creator", project_id=p.id, max_amount="7.00", currency="USD")
            o1.approvals.decide(a.id, True, o1.people.approver)
            approvals.append(a.id)
        who2 = o2.identity.authenticate("Alice Approver", PASSPHRASE)
        results, lock = [], threading.Lock()

        def worker(orch, principal, ids):
            for aid in ids:
                try:
                    orch.budget.reserve(p.id, "7.00", "USD", BC.ASSET, f"ref-{aid}", aid, principal)
                    out = "ok"
                except BudgetError as e:
                    out = "refused" if "exceed" in str(e) else f"other: {e}"
                except Exception as e:
                    out = f"error: {type(e).__name__}: {e}"
                with lock:
                    results.append(out)
        threads = [threading.Thread(target=worker, args=(o1, o1.people.approver, approvals[k::6])) for k in range(3)] + \
                  [threading.Thread(target=worker, args=(o2, who2, approvals[k::6])) for k in range(3, 6)]
        [t.start() for t in threads]
        [t.join(timeout=180) for t in threads]
        assert len(results) == 30 and set(results) <= {"ok", "refused"}, [r for r in results if r not in ("ok", "refused")][:3]
        assert results.count("ok") == 14 and results.count("refused") == 16                     # floor(100 / 7) = 14, never 15
        s = o1.budget.summary(p.id)
        assert s.reserved == 98.0 and s.available == 2.0 and not s.over_budget
        assert o1.conn.execute("SELECT SUM(amount_minor) FROM budget_reservations WHERE status='active'").fetchone()[0] == 9800
        assert o1.audit.verify_integrity()["ok"]
    finally:
        o2.close()


# ------------------------------------------------------------------ crash safety (hard kill)
WRITER = textwrap.dedent('''
    import sys
    sys.path.insert(0, {src!r}); sys.path.insert(0, {repo!r})
    from studioos.core.config import Settings
    from studioos.core.database import connect
    from studioos.studio.orchestrator import StudioOrchestrator
    from tests.conftest import AGENTS_DIR, PASSPHRASE
    s = Settings(db_path={db!r}, agents_dir=AGENTS_DIR, reports_dir={r!r}, backup_dir={b!r}, log_dir={l!r})
    o = StudioOrchestrator(connect(s.db_path), s)
    op = o.identity.authenticate("Oscar Operator", PASSPHRASE)
    p = o.projects.create_project("Crash " + sys.argv[1], "", op)
    print("ready", flush=True)
    i = 0
    while True:
        o.tasks.create_task(p.id, "C%d" % i, acceptance_criteria=["x"], actor=op)
        i += 1
''')


def test_a_hard_kill_in_the_middle_of_writes_never_corrupts_the_database_or_the_audit_chain(file_orch, tmp_path):
    """Kill -9 equivalent (taskkill /F) while a process creates tasks as fast as it can; repeat. Every task commits together with its
    audit event, so after each kill: integrity ok, no foreign-key violations, the chain verifies, tasks == task.created events."""
    from tests.conftest import REPO
    o = file_orch
    s = o.settings_
    script = tmp_path / "writer.py"
    for round_no in range(3):
        script.write_text(WRITER.format(src=str(REPO / "src"), repo=str(REPO), db=str(s.db_path), r=str(s.reports_dir), b=str(s.backup_dir),
                                        l=str(s.log_dir)), encoding="utf-8")
        proc = subprocess.Popen([sys.executable, str(script), str(round_no)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                stdin=subprocess.DEVNULL)
        assert proc.stdout.readline().strip() == "ready", proc.stderr.read()
        time.sleep(1.5 + 0.4 * round_no)                                             # let it write for a while, different phases
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        proc.wait(timeout=30)
        c = connect(s.db_path)
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        tasks = c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        created = c.execute("SELECT COUNT(*) FROM audit_log WHERE action='task.created'").fetchone()[0]
        assert tasks == created and tasks > 0, f"round {round_no}: {tasks} tasks vs {created} audit events"
        from studioos.governance.audit_manager import AuditManager
        assert AuditManager(c).verify_integrity()["ok"], f"round {round_no}: audit chain broken after the kill"
        c.close()


def test_closing_an_orchestrator_checkpoints_the_database_so_nothing_is_left_in_the_wal(tmp_path):
    s = Settings(db_path=tmp_path / "c.db", agents_dir=AGENTS_DIR, reports_dir=tmp_path / "r", backup_dir=tmp_path / "bk", log_dir=tmp_path / "l")
    o = StudioOrchestrator(init_db(s.db_path), s)
    o.bootstrap()
    people = make_people(o.identity)
    o.tasks.create_task(o.projects.create_project("Closed", "", people.operator).id, "T", acceptance_criteria=["x"], actor=people.operator)
    o.close()
    wal = s.db_path.with_name(s.db_path.name + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0, "write-ahead data was left behind by a clean close"
    c = connect(s.db_path)
    assert c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
    c.close()
