"""Phase 7: Unity registry, inspection, C# inventory, asset manifest and bounded runner.
All Unity projects here are SYNTHETIC folders; no real Unity editor is ever launched (a fake editor script stands in)."""
import hashlib
import sys
from pathlib import Path

import pytest

from studioos.core.exceptions import (AuthenticationError, ConfigurationError, ConflictError, PermissionDenied,
                                      ValidationFailed)
from studioos.integrations.unity import csharp
from studioos.integrations.unity.runner import UnityRunner

CS = '''using UnityEngine;
using System.Collections.Generic;
namespace Game.Player {
    // class Fake {}   <- comment, must be ignored
    [RequireComponent(typeof(Rigidbody))]
    public class PlayerController : MonoBehaviour, IDamageable {
        [SerializeField] private float speed = 3f;
        public int Health;
        private string label = "class InString {}";
        void Update() { GetComponent<Rigidbody>(); }
        public void TakeDamage(int amount) { }
    }
    public interface IDamageable { void TakeDamage(int amount); }
}
'''


def make_unity(root: Path, name="MyGame") -> Path:
    p = root / name
    files = {
        "ProjectSettings/ProjectVersion.txt": "m_EditorVersion: 2022.3.28f1\n",
        "ProjectSettings/ProjectSettings.asset": "PlayerSettings:\n  productName: Relic Quest\n",
        "ProjectSettings/EditorBuildSettings.asset": "EditorBuildSettings:\n  m_Scenes:\n  - enabled: 1\n    path: Assets/Scenes/Main.unity\n",
        "Packages/manifest.json": '{"dependencies": {"com.unity.textmeshpro": "3.0.6"}}',
        "Assets/Scripts/PlayerController.cs": CS,
        "Assets/Scripts/Health.cs": "public class Health : IDamageable {}",
        "Assets/Scenes/Main.unity": "scene", "Assets/Scenes/Main.unity.meta": "m",
        "Assets/Art/hero.png": "png",
    }
    for rel, text in files.items():
        f = p / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    return p


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(root.rglob("*")):
        if f.is_file():
            h.update(str(f.relative_to(root)).encode() + f.read_bytes())
    return h.hexdigest()


@pytest.fixture
def proj(orch):
    return orch.tasks.create_project("Relic Quest")


@pytest.fixture
def unity_dir(sandbox):
    return make_unity(sandbox.unity)


# ----------------------------------------------------------------- C# inspection
def test_csharp_parse_ignores_comments_and_strings_and_is_labelled_basic():
    d = csharp.parse_source(CS)
    names = [(t["kind"], t["name"]) for t in d["types"]]
    assert ("class", "PlayerController") in names and ("interface", "IDamageable") in names
    assert ("class", "Fake") not in names and ("class", "InString") not in names
    assert d["namespaces"] == ["Game.Player"] and d["unity_behaviour"] is True
    assert "Rigidbody" in d["component_references"] and "TakeDamage" in d["methods"]
    assert "float speed" in d["fields"]


def test_inventory_maps_dependencies_and_declares_it_is_not_semantic(unity_dir):
    inv = csharp.inventory(unity_dir)
    assert inv["analysis"] == "basic_regex_not_semantic" and inv["script_count"] == 2
    assert inv["dependencies"] == {"Assets/Scripts/Health.cs": ["Assets/Scripts/PlayerController.cs"]}
    assert any(t["name"] == "IDamageable" for s in inv["scripts"] for t in s["types"])


def test_compiler_log_ingestion():
    log = ("Assets/A.cs(10,5): error CS0103: The name 'x' does not exist\n"
           "Assets/B.cs(1,1): warning CS0168: unused\nrandom line\n")
    r = csharp.ingest_compiler_log(log)
    assert r["error_count"] == 1 and r["warning_count"] == 1
    assert r["errors"][0]["code"] == "CS0103" and r["errors"][0]["line"] == "10"


# -------------------------------------------------------------------- registry
def test_register_inspect_and_inspection_is_read_only(orch, proj, unity_dir):
    before = tree_hash(unity_dir)
    rec = orch.unity_registry.register(proj.id, str(unity_dir), orch.people.operator)
    assert rec.editor_version == "2022.3.28f1" and rec.status == "registered" and rec.owner == "Oscar Operator"
    rec = orch.unity_registry.inspect(proj.id, orch.people.operator)
    assert rec.status == "valid" and rec.health in ("ok", "warning") and rec.last_inspected_at
    assert rec.inspection["scenes"][0]["in_build_settings"] is True
    assert rec.inspection["packages"] == {"com.unity.textmeshpro": "3.0.6"}
    assert rec.inspection["csharp"]["script_count"] == 2
    assert tree_hash(unity_dir) == before                      # nothing in the Unity project changed
    assert orch.audit.query(action_prefix="unity.registered")[0].project_id == proj.id


def test_registration_is_restricted_to_approved_roots_and_real_unity_projects(orch, proj, sandbox, tmp_path):
    outside = make_unity(sandbox.outside, "Other")
    with pytest.raises(PermissionDenied, match="outside the allowed"):
        orch.unity_registry.register(proj.id, str(outside), orch.people.operator)
    with pytest.raises(PermissionDenied):
        orch.unity_registry.register(proj.id, str(sandbox.unity / ".." / "outside" / "Other"), orch.people.operator)
    with pytest.raises(PermissionDenied):
        orch.unity_registry.register(proj.id, "relative/path", orch.people.operator)
    (sandbox.unity / "empty").mkdir()
    with pytest.raises(ValidationFailed, match="not a Unity project"):
        orch.unity_registry.register(proj.id, str(sandbox.unity / "empty"), orch.people.operator)
    assert orch.unity_registry.list() == []


def test_registration_needs_a_verified_human_operator(orch, proj, unity_dir):
    for who in (orch.people.viewer, orch.agent_principal("unity_programmer"), "Vidhya", None):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            orch.unity_registry.register(proj.id, str(unity_dir), who)
    assert orch.unity_registry.list() == []


def test_one_unity_project_per_studio_project_and_no_overlap(orch, proj, sandbox, unity_dir):
    orch.unity_registry.register(proj.id, str(unity_dir), orch.people.operator)
    with pytest.raises(ConflictError):
        orch.unity_registry.register(proj.id, str(make_unity(sandbox.unity, "Second")), orch.people.operator)
    other = orch.tasks.create_project("Other game")
    with pytest.raises(ConflictError, match="overlaps"):
        orch.unity_registry.register(other.id, str(unity_dir), orch.people.operator)
    nested = make_unity(unity_dir / "Assets", "Nested")
    with pytest.raises(ConflictError, match="overlaps"):
        orch.unity_registry.register(other.id, str(nested), orch.people.operator)


def test_inspect_reports_missing_when_the_folder_disappears(orch, proj, unity_dir):
    import shutil
    orch.unity_registry.register(proj.id, str(unity_dir), orch.people.operator)
    shutil.rmtree(unity_dir)
    rec = orch.unity_registry.inspect(proj.id, orch.people.operator)
    assert rec.status == "missing" and rec.health == "error"


def test_wrong_unity_version_is_invalid(orch, proj, unity_dir):
    (unity_dir / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 2021.3.1f1\n")
    orch.unity_registry.register(proj.id, str(unity_dir), orch.people.operator)
    rec = orch.unity_registry.inspect(proj.id, orch.people.operator)
    assert rec.status == "invalid" and rec.health == "error" and "2022.3" in rec.health_detail


# ---------------------------------------------------------------------- assets
def test_listing_an_asset_never_means_it_exists(orch, proj, unity_dir):
    orch.unity_registry.register(proj.id, str(unity_dir), orch.people.operator)
    a = orch.unity_registry.add_asset(proj.id, "Hero sprite", "texture", orch.people.operator, source="Asset Creator brief")
    assert a.status == "planned" and a.file_verified is False and a.location == ""
    orch.unity_registry.set_asset_status(a.id, "in_production", orch.people.operator)
    with pytest.raises(ValidationFailed, match="location"):
        orch.unity_registry.set_asset_status(a.id, "imported", orch.people.operator)
    with pytest.raises(ConflictError):
        orch.unity_registry.add_asset(proj.id, "Hero sprite", "texture", orch.people.operator)


def test_asset_import_requires_a_real_file_inside_this_projects_unity_folder(orch, proj, sandbox, unity_dir):
    orch.unity_registry.register(proj.id, str(unity_dir), orch.people.operator)
    a = orch.unity_registry.add_asset(proj.id, "Hero", "texture", orch.people.operator)
    reg = orch.unity_registry
    reg.set_asset_status(a.id, "in_production", orch.people.operator)
    with pytest.raises(ValidationFailed):
        reg.set_asset_status(a.id, "imported", orch.people.operator, location="Assets/Art/missing.png")
    other = make_unity(sandbox.unity, "Neighbour")                      # approved root, but a DIFFERENT project
    with pytest.raises(PermissionDenied):
        reg.set_asset_status(a.id, "imported", orch.people.operator, location=str(other / "Assets/Art/hero.png"))
    with pytest.raises(PermissionDenied):
        reg.set_asset_status(a.id, "imported", orch.people.operator, location="../../outside/x.png")
    ok = reg.set_asset_status(a.id, "imported", orch.people.operator, location="Assets/Art/hero.png")
    assert ok.status == "imported" and ok.file_verified and ok.location == "Assets/Art/hero.png"
    assert ok.review_state == "pending"


def test_asset_review_states_are_human_only_and_forward_only(orch, proj, unity_dir):
    reg = orch.unity_registry
    reg.register(proj.id, str(unity_dir), orch.people.operator)
    a = reg.add_asset(proj.id, "Hero", "texture", orch.people.operator)
    agent = orch.agent_principal("asset_creator")
    reg.set_asset_status(a.id, "requested", agent)                      # agents may move work along...
    reg.set_asset_status(a.id, "in_production", agent)
    reg.set_asset_status(a.id, "imported", agent, location="Assets/Art/hero.png")
    for who in (agent, orch.people.viewer):
        with pytest.raises(PermissionDenied):
            reg.set_asset_status(a.id, "reviewed", who)                 # ...but never review or approve
    with pytest.raises(ValidationFailed):
        reg.set_asset_status(a.id, "approved", orch.people.operator)    # cannot skip 'reviewed'
    reg.set_asset_status(a.id, "reviewed", orch.people.operator)
    done = reg.set_asset_status(a.id, "approved", orch.people.operator)
    assert done.status == "approved" and done.review_state == "approved"
    with pytest.raises(ValidationFailed):
        reg.set_asset_status(a.id, "in_production", orch.people.operator)   # approved is final


def test_asset_reconcile_flags_files_that_vanished(orch, proj, unity_dir):
    reg = orch.unity_registry
    reg.register(proj.id, str(unity_dir), orch.people.operator)
    a = reg.add_asset(proj.id, "Hero", "texture", orch.people.operator)
    reg.set_asset_status(a.id, "in_production", orch.people.operator)
    reg.set_asset_status(a.id, "imported", orch.people.operator, location="Assets/Art/hero.png")
    (unity_dir / "Assets/Art/hero.png").unlink()
    assert reg.reconcile_assets(proj.id)["missing_on_disk"] == ["Hero"]


def test_assets_are_isolated_per_project(orch, proj, unity_dir):
    other = orch.tasks.create_project("Other")
    orch.unity_registry.add_asset(proj.id, "Shared name", "audio", orch.people.operator)
    orch.unity_registry.add_asset(other.id, "Shared name", "audio", orch.people.operator)
    assert [a.project_id for a in orch.unity_registry.assets(proj.id)] == [proj.id]
    assert [a.project_id for a in orch.unity_registry.assets(other.id)] == [other.id]


# ----------------------------------------------------------------------- runner
def tid(orch, proj):
    """An open task of this project to attach Unity runs to (every run must belong to a task)."""
    existing = orch.tasks.list_tasks(project_id=proj.id)
    if existing:
        return existing[0].id
    return orch.tasks.create_task(proj.id, "Build task", acceptance_criteria=["builds"]).id


FAKE = r'''
import sys, pathlib, time
d = pathlib.Path(sys.argv[1]); mode = sys.argv[2]
(d / "unity.log").write_text("log line\n" + ("Assets/A.cs(1,2): error CS0103: x\n" if mode == "cserr" else ""))
if mode in ("ok", "cserr"):
    (d / "build").mkdir(exist_ok=True); (d / "build" / "Game.exe").write_bytes(b"MZ")
if mode == "tests_ok":
    (d / "TestResult.xml").write_text('<test-run total="3" passed="3" failed="0" skipped="0"></test-run>')
if mode == "tests_fail":
    (d / "TestResult.xml").write_text('<test-run total="3" passed="2" failed="1" skipped="0"></test-run>')
if mode == "fail": sys.exit(3)
if mode == "sleep": time.sleep(30)
'''


class FakeRunner(UnityRunner):
    allowed_editor_names = ("python.exe", "python", "python3", "unity.exe")   # stand-in editor for tests
    mode = "ok"
    seen_argv: list = []

    def build_argv(self, editor, project_path, kind, run_dir, **kw):
        real = super().build_argv(editor, project_path, kind, run_dir, **kw)   # still validates like production
        FakeRunner.seen_argv = real
        script = run_dir.parent.parent.parent / "fake_editor.py"
        script.write_text(FAKE, encoding="utf-8")
        return [sys.executable, str(script), str(run_dir), self.mode]


@pytest.fixture
def runner(orch, proj, unity_dir, sandbox):
    orch.settings.unity_execution_enabled = True
    orch.settings.unity_editor_path = Path(sys.executable)
    orch.settings.unity_run_timeout_seconds = 20.0
    orch.unity_registry.register(proj.id, str(unity_dir), orch.people.operator)
    orch.unity_registry.inspect(proj.id, orch.people.operator)
    r = FakeRunner(orch.conn, orch.unity_registry, orch.identity, orch.fs, orch.settings, audit=orch.audit,
                   policy=orch.policy, tasks=orch.tasks)
    return r


def test_execution_is_disabled_by_default_and_reports_why(orch, proj, unity_dir):
    st = orch.unity_runner.status()
    assert st["operational"] is False and "disabled" in st["reason"]
    orch.unity_registry.register(proj.id, str(unity_dir), orch.people.operator)
    with pytest.raises((ConfigurationError, PermissionDenied)):
        orch.unity_runner.run_build(proj.id, orch.people.operator, task_id=tid(orch, proj))
    assert orch.unity_runner.runs(proj.id) == []


def test_argv_is_an_argument_list_with_fixed_flags_only(orch, proj, unity_dir, tmp_path):
    r = orch.unity_runner
    argv = r.build_argv(Path("C:/Unity/Unity.exe"), unity_dir, "build", tmp_path, target="StandaloneWindows64")
    assert isinstance(argv, list) and all(isinstance(a, str) for a in argv)
    assert "-batchmode" in argv and "-buildWindows64Player" in argv and argv[argv.index("-projectPath") + 1] == str(unity_dir)
    with pytest.raises(ValidationFailed):
        r.build_argv(Path("u"), unity_dir, "build", tmp_path, target="Android; calc.exe")
    with pytest.raises(ValidationFailed):
        r.build_argv(Path("u"), unity_dir, "test", tmp_path, test_platform="x & y")
    targs = r.build_argv(Path("u"), unity_dir, "test", tmp_path, test_platform="EditMode")
    assert "-quit" not in targs and "-runTests" in targs


def test_runner_source_never_uses_a_shell():
    src = (Path(__file__).resolve().parents[2] / "src/studioos/integrations/unity/runner.py").read_text(encoding="utf-8")
    assert "shell=True" not in src and "os.system" not in src and "os.popen" not in src


def test_policy_blocks_planning_only_projects_viewers_and_agents(orch, runner, proj):
    orch.projects.set_execution_mode(proj.id, "planning_only", orch.people.operator)
    with pytest.raises(PermissionDenied, match="planning_only"):
        runner.run_build(proj.id, orch.people.operator, task_id=tid(orch, proj))
    orch.projects.set_execution_mode(proj.id, "supervised", orch.people.owner)
    for who in (orch.people.viewer, orch.agent_principal("unity_programmer"), "Vidhya"):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            runner.run_build(proj.id, who, task_id=tid(orch, proj))
    assert runner.runs(proj.id) == []


def test_successful_build_requires_log_output_and_clean_compile(orch, runner, proj):
    run = runner.run_build(proj.id, orch.people.operator, task_id=tid(orch, proj))
    assert run.status == "succeeded" and run.exit_code == 0 and run.errors == 0
    assert Path(run.output_path).is_file() and Path(run.log_path).is_file()
    assert run.unity_version == "2022.3.28f1" and run.build_target == "StandaloneWindows64"
    assert run.started_at and run.finished_at and run.requested_by == "Oscar Operator"
    assert orch.audit.query(action_prefix="unity.build_succeeded")[0].project_id == proj.id


def test_exit_code_zero_without_evidence_is_not_success(orch, runner, proj):
    runner.mode = "nobuild"                                   # writes a log but no executable
    run = runner.run_build(proj.id, orch.people.operator, task_id=tid(orch, proj))
    assert run.status == "evidence_missing" and run.exit_code == 0 and "missing" in run.detail


def test_compiler_errors_fail_the_build_even_with_exit_code_zero(orch, runner, proj):
    runner.mode = "cserr"
    run = runner.run_build(proj.id, orch.people.operator, task_id=tid(orch, proj))
    assert run.status == "failed" and run.errors == 1


def test_nonzero_exit_and_timeout_are_recorded_and_the_process_is_stopped(orch, runner, proj):
    runner.mode = "fail"
    assert runner.run_build(proj.id, orch.people.operator, task_id=tid(orch, proj)).status == "failed"
    runner.mode = "sleep"
    orch.settings.unity_run_timeout_seconds = 1.0
    run = runner.run_build(proj.id, orch.people.operator, task_id=tid(orch, proj))
    assert run.status == "timed_out" and run.exit_code is None and "terminated" in run.detail


def test_test_runs_ingest_results_and_failures_are_failures(orch, runner, proj):
    runner.mode = "tests_ok"
    ok = runner.run_tests(proj.id, orch.people.operator, task_id=tid(orch, proj))
    assert ok.status == "succeeded" and (ok.test_total, ok.test_passed, ok.test_failed) == (3, 3, 0)
    runner.mode = "tests_fail"
    bad = runner.run_tests(proj.id, orch.people.operator, task_id=tid(orch, proj))
    assert bad.status == "failed" and bad.test_failed == 1
    runner.mode = "ok"                                        # exit 0 but no XML at all
    none = runner.run_tests(proj.id, orch.people.operator, task_id=tid(orch, proj))
    assert none.status == "evidence_missing"


def test_run_output_stays_inside_the_evidence_folder(orch, runner, proj, sandbox):
    run = runner.run_build(proj.id, orch.people.operator, task_id=tid(orch, proj))
    assert Path(sandbox.evidence).resolve() in Path(run.log_path).resolve().parents
    assert not list(Path(orch.unity_registry.get(proj.id).path).glob("**/Game.exe"))   # nothing written to the project


def test_invalid_registered_project_cannot_be_built(orch, runner, proj, unity_dir):
    (unity_dir / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 2021.3.1f1\n")
    orch.unity_registry.inspect(proj.id, orch.people.operator)
    with pytest.raises(ValidationFailed, match="invalid"):
        runner.run_build(proj.id, orch.people.operator, task_id=tid(orch, proj))
