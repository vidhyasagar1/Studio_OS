"""Focused verification of migration 011, the C# inspector, the Unity registry, the runner and their integration.
Synthetic projects and a stand-in editor only; real Unity is never launched."""
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from studioos.core import migrations
from studioos.core.database import connect, init_db
import sqlite3

from studioos.core.exceptions import (AuthenticationError, ConfigurationError, NotFoundError, PermissionDenied,
                                      ValidationFailed)
from studioos.integrations.unity import csharp
from studioos.integrations.unity import runner as runner_mod
from studioos.integrations.unity.runner import UnityRunner
from tests.unit.test_migrations_upgrade import _migrate_to, v6  # noqa: F401  (v6 is a fixture)
from tests.unit.test_unity_phase7 import make_unity, tree_hash

NEW_TABLES = ["project_milestones", "unity_projects", "project_assets", "unity_runs", "deliverables",
              "deliverable_versions", "deliverable_reviews", "quality_gates", "release_plans", "task_failures",
              "checkpoints"]
NEW_COLUMNS = {"genre", "platform", "engine", "production_stage", "execution_mode", "access_mode", "deleted_at", "deleted_by"}   # added by 011, checked separately
MONEY_COLUMNS = {"amount", "max_amount", "approved_budget", "amount_minor", "max_amount_minor", "approved_budget_minor"}   # converted by 018: see test_wp5
SNAPSHOT_TABLES = ["operators", "projects", "agents", "approvals", "budget_allocations", "budget_entries", "tasks",
                   "memory_entries", "audit_log", "unity_builds", "unity_test_runs"]


def snapshot(c, tables):
    out = {}
    for t in tables:
        cols = [r[1] for r in c.execute(f"PRAGMA table_info({t})") if r[1] not in NEW_COLUMNS | MONEY_COLUMNS]
        out[t] = [tuple(r) for r in c.execute(f"SELECT {','.join(cols)} FROM {t} ORDER BY 1")]
    return out


# ============================================================ 1. migration 011
def test_011_applies_to_a_fresh_database_and_the_actual_version_is_12(tmp_path):
    c = init_db(tmp_path / "fresh.db")
    files = migrations.discover()
    assert migrations.current_version(c) == migrations.latest_version() == len(files) == 21
    assert [r[0] for r in c.execute("SELECT version FROM schema_migrations ORDER BY version")][-1] == "021_soft_delete"
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert set(NEW_TABLES) <= tables
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    cols = {r[1] for r in c.execute("PRAGMA table_info(projects)")}
    assert {"genre", "platform", "engine", "production_stage", "execution_mode"} <= cols


def test_011_upgrades_a_populated_database_keeping_every_record(v6, tmp_path):  # noqa: F811
    _migrate_to(v6, 10, tmp_path, "stage10")                                   # populated schema-10 database
    assert migrations.current_version(v6) == 10
    v6.execute("INSERT INTO unity_builds (project_id,version,status,recorded_by,created_at) VALUES (1,'0.1','failed','x','t')")
    v6.execute("INSERT INTO unity_test_runs (project_id,source_file,total,passed,failed,skipped,ingested_by,created_at) "
               "VALUES (1,'r.xml',3,3,0,0,'x','t')")
    before = snapshot(v6, SNAPSHOT_TABLES)
    counts_before = {t: len(rows) for t, rows in before.items()}
    assert all(n >= 1 for t, n in counts_before.items() if t in ("projects", "agents", "approvals", "tasks", "unity_builds"))
    assert migrations.migrate(v6) == ["011_production", "012_project_access", "013_security_ops", "014_money_guards", "015_provider_permissions", "016_audit_query_indexes", "017_audit_integrity", "018_money_minor_units", "019_provider_activations", "020_director_plans_and_outcomes", "021_soft_delete"]
    assert snapshot(v6, SNAPSHOT_TABLES) == before                              # nothing changed or was lost
    assert migrations.current_version(v6) == 21
    row = v6.execute("SELECT genre,platform,engine,production_stage,execution_mode FROM projects").fetchone()
    assert tuple(row) == ("", "PC (Steam)", "Unity 2022.3 LTS", "research", "supervised")   # defaults for old rows
    assert v6.execute("SELECT access_mode FROM projects").fetchone()[0] == "open"           # 012: legacy projects stay open
    for t in ("project_members", "project_member_events"):
        assert v6.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0
    assert v6.execute("PRAGMA foreign_key_check").fetchall() == []
    assert v6.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert v6.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    for t in NEW_TABLES:
        assert v6.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0


def test_011_foreign_keys_and_indexes_work(orch):
    c = orch.conn
    fk_targets = {}
    for t in ("unity_projects", "project_assets", "unity_runs", "deliverables", "deliverable_versions",
               "deliverable_reviews", "quality_gates", "release_plans", "task_failures", "checkpoints",
               "project_milestones"):
        fk_targets[t] = {(r["table"], r["from"]) for r in c.execute(f"PRAGMA foreign_key_list({t})")}
    assert ("projects", "project_id") in fk_targets["unity_runs"] and ("tasks", "task_id") in fk_targets["unity_runs"]
    assert ("deliverables", "deliverable_id") in fk_targets["deliverable_versions"]
    assert ("unity_runs", "build_run_id") in fk_targets["release_plans"]
    assert ("approvals", "approval_id") in fk_targets["release_plans"]
    idx = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert "idx_unity_runs_project" in idx
    for sql in ("INSERT INTO unity_runs (project_id,kind,started_at,requested_by) VALUES (999,'build','t','x')",
                "INSERT INTO deliverables (project_id,type,title,created_by,created_at,updated_at) VALUES (999,'other','t','x','t','t')",
                "INSERT INTO project_assets (project_id,name,asset_type,created_by,created_at,updated_at) VALUES (999,'a','t','x','t','t')"):
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            c.execute(sql)
    unique = {r["name"] for r in c.execute("PRAGMA index_list(unity_projects)")}
    assert unique, "unity_projects must carry unique indexes (one project per studio project, one path)"


def test_011_failure_rolls_back_completely_and_rerun_is_idempotent(tmp_path):
    c = connect(tmp_path / "x.db")
    work = _migrate_to(c, 11, tmp_path, "all11")
    assert migrations.current_version(c) == 11
    (work / "012_broken.sql").write_text("CREATE TABLE zz_partial (id INTEGER);\nINSERT INTO no_such_table VALUES (1);\n",
                                         encoding="utf-8")
    from studioos.core.exceptions import StudioOSError
    with pytest.raises(StudioOSError, match="012_broken.sql failed"):
        migrations.migrate(c, work)
    assert migrations.current_version(c) == 11                                 # version not advanced
    assert c.execute("SELECT 1 FROM sqlite_master WHERE name='zz_partial'").fetchone() is None   # nothing half-applied
    assert c.execute("SELECT COUNT(*) FROM schema_migrations WHERE version='012_broken'").fetchone()[0] == 0
    (work / "012_broken.sql").unlink()
    shape = c.execute("SELECT type,name FROM sqlite_master ORDER BY 1,2").fetchall()
    assert migrations.migrate(c, work) == [] and migrations.migrate(c, work) == []        # nothing applied again
    assert c.execute("SELECT type,name FROM sqlite_master ORDER BY 1,2").fetchall() == shape
    assert c.execute("SELECT COUNT(*) FROM schema_migrations WHERE version='011_production'").fetchone()[0] == 1


# ============================================================ 2. C# inspector
def test_empty_and_whitespace_sources():
    for src in ("", "   \n\t\n", "// only a comment", "/* only a block comment */"):
        d = csharp.parse_source(src)
        assert d["types"] == [] and d["methods"] == [] and d["namespaces"] == [] and d["unity_behaviour"] is False


def test_namespaces_types_methods_fields_and_nested_classes():
    d = csharp.parse_source('''
namespace Game.Core
{
    public interface IUnit { void Tick(); }
    public abstract class Unit : IUnit
    {
        public int Hp;
        [SerializeField] private float speed = 2f;
        public abstract void Tick();
        protected virtual int Compute(int a) => a * 2;
        public class Nested { public void Inner() { } }
    }
    public enum Kind : byte { A, B }
    public struct Pt { public int X; }
}''')
    kinds = {(t["kind"], t["name"]) for t in d["types"]}
    assert kinds == {("interface", "IUnit"), ("class", "Unit"), ("class", "Nested"), ("enum", "Kind"), ("struct", "Pt")}
    assert d["namespaces"] == ["Game.Core"]
    assert {"Tick", "Compute", "Inner"} <= set(d["methods"])
    assert {"int Hp", "float speed", "int X"} <= set(d["fields"])
    assert next(t for t in d["types"] if t["name"] == "Unit")["bases"] == ["IUnit"]
    assert next(t for t in d["types"] if t["name"] == "Kind")["bases"] == ["byte"]


def test_multiline_declarations_generics_and_constraints():
    d = csharp.parse_source('''
public class Repo<TKey, TValue>
    : Base<TKey>,
      IDisposable
    where TKey : struct
{
    public async System.Threading.Tasks.Task<int> Load<T>(
        string path,
        int retries = 3)
        where T : class
    {
        return 1;
    }
    void Update()
    {
    }
}''')
    t = d["types"][0]
    assert t["name"] == "Repo" and t["bases"] == ["Base<TKey>", "IDisposable"]
    assert {"Load", "Update"} <= set(d["methods"])


def test_misleading_keywords_in_comments_and_strings_are_ignored():
    d = csharp.parse_source('''
// public class CommentedOut { }
/* namespace Hidden { class AlsoHidden { void Nope() {} } } */
public class Real {
    string a = "public class InString { }";
    string b = "// this is not a comment"; public class AfterString { }
    string c = @"line one
public class InVerbatim { }
with ""quotes"" inside";
    string d = $"{x} namespace NotANamespace";
    char q = '"';
    public void Method() { }
}''')
    names = {t["name"] for t in d["types"]}
    assert names == {"Real", "AfterString"}                    # AfterString really follows a string containing //
    assert d["namespaces"] == [] and "Nope" not in d["methods"] and "Method" in d["methods"]


def test_unterminated_block_comment_and_unterminated_string_do_not_crash():
    d = csharp.parse_source("public class A { }\n/* unterminated class Ghost { }")
    assert [t["name"] for t in d["types"]] == ["A"]
    d = csharp.parse_source('public class B { string s = "never closed;\n}\npublic class C { }')
    assert {"B", "C"} <= {t["name"] for t in d["types"]}


def test_unicode_identifiers():
    d = csharp.parse_source("namespace Jeu.Café { public class Joueur { public void 攻撃する() { } public int Größe; } }")
    assert d["namespaces"] == ["Jeu.Café"] and d["types"][0]["name"] == "Joueur"
    assert "攻撃する" in d["methods"] and "int Größe" in d["fields"]


def test_malformed_and_binary_sources_never_raise():
    for src in ("class {{{{ ((( ;;; }}}}", "public class", "namespace", "\x00\x01\x02 public class", "void (((((((",
                "public void M(" + "int a," * 5000, "}" * 10000, "<<<<>>>>" * 5000):
        d = csharp.parse_source(src)
        assert set(d) >= {"namespaces", "types", "methods", "fields", "usings"}


def test_regexes_are_not_vulnerable_to_catastrophic_backtracking():
    attacks = ["public " * 40000, "a" * 900_000, "void f(" * 60000, '"' * 400000, '@"' * 200000, "/*" * 300000,
               "class A<" * 50000, "public void M(int a) { }\n" * 30000]
    start = time.time()
    for a in attacks:
        csharp.parse_source(a[:1_000_000])
    assert time.time() - start < 10


def test_very_large_files_are_skipped_not_parsed(tmp_path):
    root = make_unity(tmp_path)
    big = root / "Assets" / "Scripts" / "Huge.cs"
    big.write_text("public class Huge { }\n" + "// pad\n" * 200_000, encoding="utf-8")
    assert big.stat().st_size > csharp.MAX_FILE_BYTES
    inv = csharp.inventory(root)
    assert any("Huge.cs (too large)" in s for s in inv["skipped"])
    assert "Huge" not in {t["name"] for s in inv["scripts"] for t in s["types"]}


def test_inspected_code_is_never_executed_or_loaded():
    src = (Path(csharp.__file__)).read_text(encoding="utf-8")
    for forbidden in ("subprocess", "os.system", "os.popen", "eval(", "exec(", "importlib", "ctypes",
                      "__import__", "pickle", "marshal"):
        assert forbidden not in src, forbidden
    assert not re.search(r"(?<!re\.)\bcompile\(", src)            # only re.compile of the module's own patterns
    # and behaviourally: a hostile-looking script only produces inventory text
    marker = Path(os.environ.get("TEMP", ".")) / "studioos_csharp_marker.txt"
    marker.unlink(missing_ok=True)
    payload = f'''using System.Diagnostics;
public class Evil {{ static void Main() {{ Process.Start("cmd", "/c echo pwned > {marker}"); }} }}
import os; os.system("echo pwned > {marker}")'''
    d = csharp.parse_source(payload)
    assert [t["name"] for t in d["types"]] == ["Evil"] and not marker.exists()


def test_the_inspector_declares_that_it_is_not_semantic_analysis(tmp_path):
    inv = csharp.inventory(make_unity(tmp_path))
    assert inv["analysis"] == "basic_regex_not_semantic"
    assert "NOT semantic analysis" in csharp.__doc__
    docs = (Path(__file__).resolve().parents[2] / "docs" / "UNITY_INTEGRATION.md").read_text(encoding="utf-8")
    assert "not full c# semantic analysis" in docs.lower() and "regex-based" in docs.lower()


# ============================================================ 3. registry
@pytest.fixture
def proj(orch):
    return orch.tasks.create_project("Verify game")


def test_register_rejects_missing_wrong_structure_and_garbage_versions(orch, proj, sandbox):
    reg, who = orch.unity_registry, orch.people.operator
    with pytest.raises(ValidationFailed, match="does not exist"):
        reg.register(proj.id, str(sandbox.unity / "NoSuchProject"), who)
    only_assets = sandbox.unity / "OnlyAssets"
    (only_assets / "Assets").mkdir(parents=True)
    with pytest.raises(ValidationFailed, match="not a Unity project"):
        reg.register(proj.id, str(only_assets), who)
    only_settings = sandbox.unity / "OnlySettings"
    (only_settings / "ProjectSettings").mkdir(parents=True)
    (only_settings / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.1f1\n")
    with pytest.raises(ValidationFailed, match="not a Unity project"):
        reg.register(proj.id, str(only_settings), who)
    a_file = sandbox.unity / "file.txt"
    a_file.write_text("x")
    with pytest.raises(ValidationFailed, match="directory"):
        reg.register(proj.id, str(a_file), who)
    junk = make_unity(sandbox.unity, "Junk")
    (junk / "ProjectSettings/ProjectVersion.txt").write_text("garbage \x00 not a version\n")
    rec = reg.register(proj.id, str(junk), who)
    assert rec.editor_version == "unknown"
    assert reg.inspect(proj.id, who).status == "invalid"
    assert len(reg.list()) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS junctions are Windows-only")
def test_junction_escapes_are_rejected_everywhere(orch, proj, sandbox):
    reg, who = orch.unity_registry, orch.people.operator
    outside_game = make_unity(sandbox.outside, "OutsideGame")
    junction = sandbox.unity / "Linked"
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside_game)], capture_output=True)
    if r.returncode != 0:
        pytest.skip("cannot create junction here")
    with pytest.raises(PermissionDenied, match="outside"):                      # registration through a junction
        reg.register(proj.id, str(junction), who)
    game = make_unity(sandbox.unity, "Game")
    secret = sandbox.outside / "Secrets"
    secret.mkdir()
    (secret / "Leak.cs").write_text("public class LeakedFromOutside { }")
    (secret / "leak.png").write_text("png")
    inner = game / "Assets" / "Escape"
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(inner), str(secret)], capture_output=True)
    if r.returncode != 0:
        pytest.skip("cannot create junction here")
    reg.register(proj.id, str(game), who)
    rec = reg.inspect(proj.id, who)                                             # inspection must not follow the junction
    names = {t for s in rec.inspection["csharp"]["scripts"] for t in s["types"]}
    assert "LeakedFromOutside" not in names
    assert not any("Escape" in s["path"] for s in rec.inspection["csharp"]["scripts"])
    assert rec.inspection["assets"]["total_assets"] == 4                        # the 4 real files; nothing from the junction
    a = reg.add_asset(proj.id, "Leak", "texture", who)
    reg.set_asset_status(a.id, "in_production", who)
    with pytest.raises(PermissionDenied):                                       # asset import through the junction
        reg.set_asset_status(a.id, "imported", who, location="Assets/Escape/leak.png")
    assert reg.get_asset(a.id).file_verified is False


def test_symlink_escape_is_rejected_when_symlinks_are_permitted(orch, proj, sandbox):
    target = make_unity(sandbox.outside, "SymTarget")
    link = sandbox.unity / "SymLinked"
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted on this machine")
    with pytest.raises(PermissionDenied, match="outside"):
        orch.unity_registry.register(proj.id, str(link), orch.people.operator)


def test_traversal_unc_device_and_relative_paths(orch, proj, sandbox):
    make_unity(sandbox.unity, "Ok")
    for bad in (str(sandbox.unity / "Ok" / ".." / ".." / "outside"), "\\\\server\\share\\Game", "//server/share/Game",
                "\\\\?\\C:\\Game", "Game", "..\\Game", str(sandbox.unity / "Ok") + ":stream", "C:\\Windows\\System32"):
        with pytest.raises((PermissionDenied, ValidationFailed)):
            orch.unity_registry.register(proj.id, bad, orch.people.operator)
    assert orch.unity_registry.list() == []


def test_projects_are_isolated_in_the_registry(orch, sandbox):
    a, b = orch.tasks.create_project("A"), orch.tasks.create_project("B")
    ga, gb = make_unity(sandbox.unity, "GA"), make_unity(sandbox.unity, "GB")
    reg, who = orch.unity_registry, orch.people.operator
    reg.register(a.id, str(ga), who)
    reg.register(b.id, str(gb), who)
    assert reg.get(a.id).path != reg.get(b.id).path
    asset = reg.add_asset(a.id, "Only in A", "texture", who)
    assert [x.id for x in reg.assets(b.id)] == []
    reg.set_asset_status(asset.id, "in_production", who)
    # B's folder cannot satisfy A's asset import
    with pytest.raises(PermissionDenied):
        reg.set_asset_status(asset.id, "imported", who, location=str(gb / "Assets" / "Art" / "hero.png"))
    before = tree_hash(gb)
    reg.inspect(a.id, who)
    assert tree_hash(gb) == before                                              # inspecting A never touches B


# ============================================================ 4. runner
FAKE2 = r'''
import sys, pathlib, time, os
d = pathlib.Path(sys.argv[1]); mode = sys.argv[2]
print("hello-from-editor", flush=True); print("warn-on-stderr", file=sys.stderr, flush=True)
(d / "cwd.txt").write_text(os.getcwd()); (d / "pid.txt").write_text(str(os.getpid()))
if mode != "nolog": (d / "unity.log").write_text("log\n")
if mode in ("ok", "nolog"): (d / "build").mkdir(exist_ok=True); (d / "build" / "Game.exe").write_bytes(b"MZ")
if mode == "emptyexe": (d / "build").mkdir(exist_ok=True); (d / "build" / "Game.exe").write_bytes(b"")
if mode == "testfail":
    (d / "TestResult.xml").write_text('<test-run total="3" passed="2" failed="1" skipped="0"><test-case fullname="Game.Tests.Breaks" result="Failed"><failure><message>boom</message></failure></test-case></test-run>')
    sys.exit(2)
if mode == "testfail_noxml": sys.exit(2)
if mode == "fail": sys.exit(3)
if mode == "sleep": time.sleep(60)
'''


class Fake2(UnityRunner):
    allowed_editor_names = ("python.exe", "python", "python3")
    mode = "ok"

    def build_argv(self, editor, project_path, kind, run_dir, **kw):
        super().build_argv(editor, project_path, kind, run_dir, **kw)           # real validation still runs
        script = run_dir.parent.parent.parent / "fake2.py"
        script.write_text(FAKE2, encoding="utf-8")
        return [sys.executable, str(script), str(run_dir), self.mode]


@pytest.fixture
def rig(orch, proj, sandbox):
    game = make_unity(sandbox.unity, "RigGame")
    orch.settings.unity_execution_enabled = True
    orch.settings.unity_editor_path = Path(sys.executable)
    orch.settings.unity_run_timeout_seconds = 20.0
    orch.unity_registry.register(proj.id, str(game), orch.people.operator)
    orch.unity_registry.inspect(proj.id, orch.people.operator)
    task = orch.tasks.create_task(proj.id, "Make a build", acceptance_criteria=["builds"])
    r = Fake2(orch.conn, orch.unity_registry, orch.identity, orch.fs, orch.settings, audit=orch.audit,
              policy=orch.policy, tasks=orch.tasks)
    return type("Rig", (), {"o": orch, "proj": proj, "task": task, "r": r, "game": game, "sb": sandbox})


def test_popen_is_called_without_a_shell_in_the_evidence_run_directory(rig, monkeypatch):
    seen = {}
    real = subprocess.Popen

    def spy(args, **kw):
        seen.update(args=args, **kw)
        return real(args, **kw)

    monkeypatch.setattr(runner_mod.subprocess, "Popen", spy)
    run = rig.r.run_build(rig.proj.id, rig.o.people.operator, task_id=rig.task.id)
    assert seen["shell"] is False and isinstance(seen["args"], list)
    assert seen["stdin"] == subprocess.DEVNULL
    cwd = Path(seen["cwd"]).resolve()
    assert Path(rig.sb.evidence).resolve() in cwd.parents and cwd.name == str(run.id)
    assert Path(rig.game).resolve() not in cwd.parents and cwd != Path(rig.game).resolve()
    assert Path((cwd / "cwd.txt").read_text()).resolve() == cwd                 # the process really ran there


def test_output_is_captured_to_the_run_directory(rig):
    run = rig.r.run_build(rig.proj.id, rig.o.people.operator, task_id=rig.task.id)
    out = (Path(run.log_path).parent / "process_output.txt").read_text()
    assert "hello-from-editor" in out and "warn-on-stderr" in out               # stdout and stderr both captured


def test_executable_allowlist(rig, tmp_path):
    o = rig.o
    real_runner = o.unity_runner                                                # production class: strict allowlist
    editor_dir = tmp_path / "UnityInstall" / "Editor"
    editor_dir.mkdir(parents=True)
    good = editor_dir / "Unity.exe"
    good.write_bytes(b"MZ")
    evil = editor_dir / "evil.exe"
    evil.write_bytes(b"MZ")
    cases = [
        (evil, "not allowlisted"),
        (Path("Unity.exe"), "absolute"),
        (tmp_path / "missing" / "Unity.exe", "not found"),
        (editor_dir, "not a file"),
        (rig.sb.unity / "Unity.exe", "must not live inside"),
        (rig.sb.evidence / "Unity.exe", "must not live inside"),
    ]
    (rig.sb.unity / "Unity.exe").write_bytes(b"MZ")
    (rig.sb.evidence / "Unity.exe").write_bytes(b"MZ")
    o.settings.unity_execution_enabled = True
    for path, why in cases:
        o.settings.unity_editor_path = path
        st = real_runner.status()
        assert st["operational"] is False and why in st["reason"], (path, st)
        with pytest.raises(ConfigurationError, match=re.escape(why)):
            real_runner.run_build(rig.proj.id, o.people.operator, task_id=rig.task.id)
    o.settings.unity_editor_path = good
    assert real_runner.status()["operational"] is True and real_runner.status()["reason"] == "ready"


def test_argument_validation_rejects_injection_attempts(rig, tmp_path):
    o, r = rig.o, rig.r
    for target in ("Android", "StandaloneWindows64 -executeMethod Evil.Run", "x; calc", "../../x", ""):
        with pytest.raises(ValidationFailed):
            UnityRunner.build_argv(r, Path("u"), rig.game, "build", tmp_path, target=target)
    for plat in ("EditMode -executeMethod X", "PlayMode;calc", "", "editmode"):
        with pytest.raises(ValidationFailed):
            UnityRunner.build_argv(r, Path("u"), rig.game, "test", tmp_path, test_platform=plat)
    with pytest.raises(ValidationFailed):
        UnityRunner.build_argv(r, Path("u"), rig.game, "deploy", tmp_path)
    with pytest.raises(ValidationFailed):
        r.run_build(rig.proj.id, o.people.operator, configuration="Release; calc", task_id=rig.task.id)
    argv = UnityRunner.build_argv(r, Path("C:/Unity/Unity.exe"), rig.game, "build", tmp_path, target="StandaloneWindows64")
    assert [a for a in argv if a.startswith("-")] == ["-batchmode", "-nographics", "-quit", "-projectPath", "-logFile",
                                                       "-buildWindows64Player"]
    assert all("executeMethod" not in a for a in argv)


def test_timeout_terminates_the_process(rig):
    rig.r.mode = "sleep"
    rig.o.settings.unity_run_timeout_seconds = 2.0
    t0 = time.time()
    run = rig.r.run_build(rig.proj.id, rig.o.people.operator, task_id=rig.task.id)
    assert time.time() - t0 < 30 and run.status == "timed_out"
    pid = Path(rig.sb.evidence) / "unity_runs" / str(rig.proj.id) / str(run.id) / "pid.txt"
    pid = int(pid.read_text())
    listing = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    assert str(pid) not in listing                                              # the process is really gone


def test_disabled_by_default_in_a_fresh_orchestrator(orch):
    assert orch.settings.unity_execution_enabled is False and orch.settings.unity_editor_path is None
    st = orch.unity_runner.status()
    assert st["operational"] is False and st["execution_enabled"] is False


def test_nonzero_exit_missing_output_and_missing_log_never_succeed(rig):
    results = {}
    for mode in ("fail", "nolog", "emptyexe", "sleep"):
        rig.r.mode = mode
        rig.o.settings.unity_run_timeout_seconds = 2.0 if mode == "sleep" else 20.0
        run = rig.r.run_build(rig.proj.id, rig.o.people.operator, task_id=rig.task.id)
        results[mode] = run.status
        assert run.status != "succeeded"
    assert results == {"fail": "failed", "nolog": "evidence_missing", "emptyexe": "evidence_missing",
                       "sleep": "timed_out"}
    rig.r.mode = "ok"
    assert rig.r.run_build(rig.proj.id, rig.o.people.operator, task_id=rig.task.id).status == "succeeded"


def test_finished_runs_are_immutable_evidence(rig):
    rig.r.mode = "fail"
    run = rig.r.run_build(rig.proj.id, rig.o.people.operator, task_id=rig.task.id)
    with pytest.raises(sqlite3.DatabaseError, match="immutable evidence"):
        rig.o.conn.execute("UPDATE unity_runs SET status='succeeded' WHERE id=?", (run.id,))
    with pytest.raises(sqlite3.DatabaseError, match="cannot be deleted"):
        rig.o.conn.execute("DELETE FROM unity_runs WHERE id=?", (run.id,))
    assert rig.r.get(run.id).status == "failed"


def test_a_start_that_cannot_launch_is_recorded_as_failed(rig, monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("no such editor")
    monkeypatch.setattr(runner_mod.subprocess, "Popen", boom)
    run = rig.r.run_build(rig.proj.id, rig.o.people.operator, task_id=rig.task.id)
    assert run.status == "failed" and "could not start" in run.detail


# ============================================================ 5. integration
def test_every_run_needs_a_task_of_the_same_open_project(rig):
    o, r = rig.o, rig.r
    with pytest.raises(ValidationFailed, match="task"):
        r.run_build(rig.proj.id, o.people.operator)                              # no task
    other = o.tasks.create_project("Other")
    foreign = o.tasks.create_task(other.id, "Elsewhere", acceptance_criteria=["x"])
    with pytest.raises(PermissionDenied, match="different project"):
        r.run_build(rig.proj.id, o.people.operator, task_id=foreign.id)
    with pytest.raises(NotFoundError):
        r.run_build(rig.proj.id, o.people.operator, task_id=99999)
    assert r.runs(rig.proj.id) == []                                            # nothing was even started
    run = r.run_build(rig.proj.id, o.people.operator, task_id=rig.task.id)
    assert (run.project_id, run.task_id) == (rig.proj.id, rig.task.id)


def test_every_execution_has_project_task_and_audit_events(rig):
    o = rig.o
    for mode in ("ok", "fail"):
        rig.r.mode = mode
        run = rig.r.run_build(rig.proj.id, o.people.operator, task_id=rig.task.id)
        events = [e for e in o.audit.query(project_id=rig.proj.id, action_prefix="unity.build")
                  if e.details.get("run_id") == run.id]
        assert {e.action for e in events} == {"unity.build_started", f"unity.build_{run.status}"}
        assert all(e.project_id == rig.proj.id and e.details["task_id"] == rig.task.id and e.actor_verified for e in events)
        assert [e.result for e in events if e.action.endswith(run.status)] == ["success" if run.status == "succeeded" else "failure"]


def test_every_unity_action_goes_through_policy_then_authorization(rig, monkeypatch):
    o = rig.o
    calls = []
    real = o.policy.enforce

    def spy(domain, action, **kw):
        calls.append((domain, action))
        return real(domain, action, **kw)

    monkeypatch.setattr(o.policy, "enforce", spy)
    who = o.people.operator
    o.unity_registry.inspect(rig.proj.id, who)
    a = o.unity_registry.add_asset(rig.proj.id, "Spy asset", "audio", who)
    o.unity_registry.set_asset_status(a.id, "requested", who)
    o.unity_registry.add_usage_reference(a.id, "Scene1", who)
    rig.r.run_build(rig.proj.id, who, task_id=rig.task.id)
    assert ("unity", "inspect") in calls and calls.count(("unity", "asset_update")) == 3 and ("unity", "execute") in calls
    other = o.tasks.create_project("Reg")
    o.unity_registry.register(other.id, str(make_unity(rig.sb.unity, "RegGame")), who)
    assert ("unity", "register") in calls


@pytest.mark.parametrize("action", ["register", "inspect", "asset_update", "execute"])
def test_a_policy_denial_stops_each_unity_action(rig, action):
    o = rig.o
    from studioos.governance.policy_manager import deny
    o.policy._rules[("unity", action)] = lambda *a: deny("test", "blocked by test policy")
    who, reg = o.people.operator, o.unity_registry
    calls = {
        "register": lambda: reg.register(o.tasks.create_project("Blocked").id, str(make_unity(rig.sb.unity, "Blk")), who),
        "inspect": lambda: reg.inspect(rig.proj.id, who),
        "asset_update": lambda: reg.add_asset(rig.proj.id, "Denied", "x", who),
        "execute": lambda: rig.r.run_build(rig.proj.id, who, task_id=rig.task.id),
    }
    with pytest.raises(PermissionDenied, match="blocked by test policy"):
        calls[action]()
    if action == "execute":
        assert rig.r.runs(rig.proj.id) == []
    if action == "asset_update":
        assert reg.assets(rig.proj.id) == []


def test_unverified_callers_are_refused_by_every_unity_action(rig):
    o = rig.o
    reg = o.unity_registry
    for who in ("Vidhya", None, o.people.viewer):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            reg.inspect(rig.proj.id, who)
        with pytest.raises((PermissionDenied, AuthenticationError)):
            reg.add_asset(rig.proj.id, "x", "y", who)
        with pytest.raises((PermissionDenied, AuthenticationError)):
            rig.r.run_tests(rig.proj.id, who, task_id=rig.task.id)
    agent = o.agent_principal("unity_programmer")
    for call in (lambda: reg.inspect(rig.proj.id, agent), lambda: rig.r.run_build(rig.proj.id, agent, task_id=rig.task.id)):
        with pytest.raises(PermissionDenied):
            call()
    assert rig.r.runs(rig.proj.id) == []


def test_a_forged_or_expired_principal_cannot_run_unity(rig):
    from dataclasses import replace
    forged = replace(rig.o.people.operator, role="owner")
    with pytest.raises(AuthenticationError):
        rig.r.run_build(rig.proj.id, forged, task_id=rig.task.id)


def test_a_failed_test_run_with_exit_code_2_is_recorded_with_counts_and_the_failing_names(rig):
    rig.r.mode = "testfail"
    run = rig.r.run_tests(rig.proj.id, rig.o.people.operator, "EditMode", rig.task.id)
    assert run.status == "failed" and run.exit_code == 2
    assert (run.test_total, run.test_passed, run.test_failed) == (3, 2, 1)
    assert "Game.Tests.Breaks" in run.detail and "1 failed" in run.detail


def test_exit_code_2_without_a_usable_result_file_is_still_a_plain_failure(rig):
    rig.r.mode = "testfail_noxml"
    run = rig.r.run_tests(rig.proj.id, rig.o.people.operator, "EditMode", rig.task.id)
    assert run.status == "failed" and run.exit_code == 2 and run.test_total is None and run.detail == "exit code 2"


# ---- WP8: naming warning found by the real-Unity validation
def test_two_behaviours_in_one_file_are_flagged_because_unity_binds_a_behaviour_to_its_file(tmp_path):
    from studioos.integrations.unity import csharp
    g = tmp_path / "G"
    (g / "Assets").mkdir(parents=True)
    (g / "ProjectSettings").mkdir()
    (g / "Assets" / "Interaction.cs").write_text(
        "using UnityEngine;\nnamespace X { public class Interactable : MonoBehaviour {}\n public class PlayerInteractor : MonoBehaviour {} }\n")
    (g / "Assets" / "Fine.cs").write_text("using UnityEngine;\npublic class Fine : MonoBehaviour {}\n")
    (g / "Assets" / "Derived.cs").write_text("public class Child : Fine {}\n")
    (g / "Assets" / "Plain.cs").write_text("public class NotABehaviour {}\npublic enum Mode { A }\n")
    w = csharp.inventory(g)["naming_warnings"]
    joined = " ".join(w)
    assert len(w) == 3 and "class Interactable" in joined and "class PlayerInteractor" in joined      # neither matches Interaction.cs
    assert "class Child" in joined and "Derived.cs" in joined                                          # inherits a behaviour in the project
    assert "Fine.cs: class Fine" not in joined and "NotABehaviour" not in joined and "Mode" not in joined


def test_inspection_reports_a_warning_health_for_naming_problems_but_keeps_the_project_valid(orch, proj, sandbox):
    game = make_unity(sandbox.unity, "Naming")
    (game / "Assets" / "Scripts").mkdir(exist_ok=True)
    (game / "Assets" / "Scripts" / "Mixed.cs").write_text("using UnityEngine;\npublic class Other : MonoBehaviour {}\n")
    orch.unity_registry.register(proj.id, str(game), orch.people.operator)
    rec = orch.unity_registry.inspect(proj.id, orch.people.operator)
    assert rec.status == "valid" and rec.health == "warning" and "class Other" in rec.health_detail
    assert any("Mixed.cs" in w for w in rec.inspection["csharp"]["naming_warnings"])
