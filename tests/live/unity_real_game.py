"""Real Unity validation on a DISPOSABLE game project (WP8).

Generates a small playable project (player, follow camera, enemy, health, interaction, one scene, EditMode + PlayMode tests) from
`tests/live/unity_game_template` into a scratch directory, then drives the real Unity 2022.3 editor through StudioOS itself:
inspect, build configuration, EditMode tests, PlayMode tests, Windows build, artifact checks, a smoke run of the built player,
controlled compiler-error and test-failure injection with recovery, and audit verification. Nothing here touches an existing user
project: the project, the database, the evidence folder and every log live under the chosen work directory.

Run it deliberately (takes roughly 10-20 minutes, uses CPU/GPU-less batch mode):
    .venv\\Scripts\\python.exe -m tests.live.unity_real_game --workdir <empty scratch folder>
or through pytest with STUDIOOS_REAL_UNITY_TESTS=1 (tests/live/test_unity_real_game.py).

Unity itself may contact its licensing/package services as part of its normal operation. The manifest references only packages that
ship inside the editor install (file: tarballs), so no package registry is needed."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Optional

REPO = Path(__file__).resolve().parents[2]
TEMPLATE = Path(__file__).resolve().parent / "unity_game_template"
DEFAULT_EDITOR = Path(r"C:\Program Files\Unity\Hub\Editor\2022.3.28f1\Editor\Unity.exe")
UNITY_VERSION_LINE = "m_EditorVersion: 2022.3.28f1\nm_EditorVersionWithRevision: 2022.3.28f1 (6bae5ce6b222)\n"
BUILTIN_MODULES = ["ai", "animation", "audio", "imgui", "jsonserialize", "physics", "ui"]


def editor_path() -> Path:
    return Path(os.environ.get("STUDIOOS_REAL_UNITY_EDITOR", str(DEFAULT_EDITOR)))


def manifest(editor: Path) -> dict:
    """Test Framework and NUnit come from tarballs inside the editor install, so no registry access is needed."""
    pkgs = editor.parent / "Data" / "Resources" / "PackageManager" / "Editor"
    deps: dict[str, str] = {
        "com.unity.test-framework": "file:" + (pkgs / "com.unity.test-framework-1.1.33.tgz").as_posix(),
        "com.unity.ext.nunit": "file:" + (pkgs / "com.unity.ext.nunit-1.0.6.tgz").as_posix(),
    }
    for m in BUILTIN_MODULES:
        deps[f"com.unity.modules.{m}"] = "1.0.0"
    return {"dependencies": deps}


def generate_project(dest: Path, editor: Path) -> None:
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError(f"{dest} is not empty; refusing to write into an existing folder")
    shutil.copytree(TEMPLATE / "Assets", dest / "Assets")
    (dest / "ProjectSettings").mkdir(parents=True)
    (dest / "ProjectSettings" / "ProjectVersion.txt").write_text(UNITY_VERSION_LINE, encoding="utf-8")
    (dest / "Packages").mkdir()
    (dest / "Packages" / "manifest.json").write_text(json.dumps(manifest(editor), indent=2), encoding="utf-8")


class Report:
    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []
        self.facts: dict[str, Any] = {}

    def run(self, name: str, fn: Callable[[], Any], log: Callable[[str], None]) -> Any:
        t0 = time.time()
        try:
            detail = fn()
            ok, err = True, ""
        except Exception as e:                                  # a failed step is recorded, never hidden; later steps still run
            detail, ok, err = None, False, f"{type(e).__name__}: {e}"
            err += "\n" + "".join(traceback.format_exc(limit=3))[-600:]
        self.steps.append({"step": name, "ok": ok, "seconds": round(time.time() - t0, 1),
                           "detail": detail if ok else err})
        log(f"[{'OK ' if ok else 'FAIL'}] {name} ({self.steps[-1]['seconds']}s): {str(self.steps[-1]['detail'])[:300]}")
        return detail if ok else None

    def ok(self, name: str) -> bool:
        return any(s["step"] == name and s["ok"] for s in self.steps)


def _direct_unity(editor: Path, project: Path, log_file: Path, *extra: str, timeout: int = 900) -> int:
    """Setup-only invocation (scene creation). The StudioOS runner deliberately has no -executeMethod; fixture setup is therefore
    done here, outside StudioOS, and is reported as such."""
    argv = [str(editor), "-batchmode", "-nographics", "-quit", "-projectPath", str(project), "-logFile", str(log_file), *extra]
    return subprocess.run(argv, shell=False, timeout=timeout, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, cwd=str(log_file.parent)).returncode


def validate(workdir: Path, editor: Optional[Path] = None, log: Callable[[str], None] = print) -> dict[str, Any]:
    editor = editor or editor_path()
    if not editor.is_file():
        raise FileNotFoundError(f"Unity editor not found at {editor}")
    sys.path.insert(0, str(REPO / "src"))
    sys.path.insert(0, str(REPO))
    from studioos.core.config import Settings
    from studioos.core.database import init_db
    from studioos.studio.orchestrator import StudioOrchestrator
    from tests.conftest import make_people

    workdir.mkdir(parents=True, exist_ok=True)
    projects, evidence, logs = workdir / "projects", workdir / "evidence", workdir / "logs"
    for d in (projects, evidence, logs, workdir / "import", workdir / "db"):
        d.mkdir(exist_ok=True)
    project = projects / "DisposableGame"
    rep = Report()
    rep.facts.update({"editor": str(editor), "workdir": str(workdir), "template": "tests/live/unity_game_template"})

    rep.run("generate disposable project", lambda: (generate_project(project, editor), "files: " + str(
        sum(1 for _ in project.rglob("*") if _.is_file())))[1], log)
    rep.run("fixture setup: first open, compile, build the scene (direct Unity, -executeMethod)", lambda: _setup(editor, project, logs), log)

    settings = Settings(db_path=workdir / "db" / "validation.db", agents_dir=REPO / "agents", reports_dir=workdir / "reports",
                        backup_dir=workdir / "bk", log_dir=logs, unity_roots=[projects], import_roots=[workdir / "import"],
                        evidence_roots=[evidence], unity_editor_path=editor, unity_execution_enabled=True,
                        unity_run_timeout_seconds=1500)
    o = StudioOrchestrator(init_db(settings.db_path), settings)
    o.bootstrap()
    o.people = make_people(o.identity)
    op = o.people.operator
    proj = o.projects.create_project("Disposable validation game", "WP8 real Unity validation", op)
    task = o.tasks.create_task(proj.id, "Validate the build pipeline", acceptance_criteria=["builds"], actor=op)

    def runner_step(label: str, call: Callable[[], Any], expect: str) -> Any:
        def go():
            r = call()
            if r.status != expect:
                raise AssertionError(f"expected {expect}, got {r.status}: {r.detail}")
            return {"run_id": r.id, "status": r.status, "exit_code": r.exit_code, "errors": r.errors, "warnings": r.warnings,
                    "tests": [r.test_total, r.test_passed, r.test_failed], "detail": r.detail}
        return rep.run(label, go, log)

    rep.run("register in StudioOS", lambda: o.unity_registry.register(proj.id, str(project), op).status, log)

    def inspect():
        r = o.unity_registry.inspect(proj.id, op)
        ins = r.inspection
        rep.facts["inspection"] = {"status": r.status, "health": r.health, "editor_version": r.editor_version,
                                   "scenes": ins["scenes"], "packages": ins["packages"],
                                   "csharp_types": sorted({t for s in ins["csharp"]["scripts"] for t in s["types"]})}
        if r.status != "valid":
            raise AssertionError(f"{r.status}: {r.health_detail}")
        return rep.facts["inspection"]
    rep.run("inspect (version, packages, scenes, C# inventory)", inspect, log)
    rep.run("build configuration validation", lambda: _ok(o.unity_registry.validate_build_configuration(proj.id), "buildable"), log)
    rep.run("asset validation", lambda: _ok(o.unity_registry.validate_assets(proj.id), "valid"), log)

    runner_step("EditMode tests through StudioOS", lambda: o.unity_runner.run_tests(proj.id, op, "EditMode", task.id), "succeeded")
    runner_step("PlayMode tests through StudioOS", lambda: o.unity_runner.run_tests(proj.id, op, "PlayMode", task.id), "succeeded")
    build = runner_step("Windows build through StudioOS", lambda: o.unity_runner.run_build(proj.id, op, task_id=task.id), "succeeded")

    def verify_artifacts():
        run = [r for r in o.unity_runner.runs(proj.id, "build") if r.status == "succeeded"][-1]
        exe = Path(run.output_path)
        data = exe.with_name(exe.stem + "_Data")
        log_text = Path(run.log_path).read_text(encoding="utf-8", errors="replace")
        facts = {"exe": str(exe), "exe_bytes": exe.stat().st_size, "pe_magic": exe.read_bytes()[:2].decode("latin1"),
                 "data_dir": data.is_dir(), "game_assembly": (data / "Managed" / "StudioOS.Game.dll").is_file(),
                 "level0": (data / "level0").is_file(), "build_marker": "Build Finished, Result: Success" in log_text,
                 "log_bytes": len(log_text), "compiler_errors": run.errors}
        rep.facts["artifacts"] = facts
        bad = [k for k in ("data_dir", "game_assembly", "level0", "build_marker") if not facts[k]]
        if facts["pe_magic"] != "MZ" or facts["exe_bytes"] < 10_000 or bad:
            raise AssertionError(f"artifact checks failed: {facts}")
        return facts
    if build is not None:
        rep.run("artifact verification (exe, data, assemblies, scene, log marker)", verify_artifacts, log)
        rep.run("smoke run of the built player (scripted play-through)", lambda: _smoke(Path(rep.facts["artifacts"]["exe"]), logs), log)

    # ---- controlled failure injection (disposable project only), each followed by recovery
    broken = project / "Assets" / "Scripts" / "Runtime" / "Injected.cs"

    def inject_compile_error(label: str, source: str, expect_category: str):
        def go():
            broken.write_text(source, encoding="utf-8")
            r = o.unity_runner.run_build(proj.id, op, task_id=task.id)
            if r.status != "failed" or r.errors < 1:
                raise AssertionError(f"expected failed with compiler errors, got {r.status} errors={r.errors}: {r.detail}")
            text = Path(r.log_path).read_text(encoding="utf-8", errors="replace")
            from studioos.integrations.unity.csharp import ingest_compiler_log
            diag = ingest_compiler_log(text)
            cats = diag["by_category"]["errors"]
            rep.facts[f"injected_{label}"] = {"status": r.status, "exit_code": r.exit_code, "errors": r.errors,
                                              "by_category": cats, "marker": diag["marker"], "detail": r.detail,
                                              "sample": [f"{e['code']} {e['file']}({e['line']},{e['col']})" for e in diag["errors"][:3]]}
            if expect_category not in cats:
                raise AssertionError(f"expected category {expect_category}, got {cats}")
            return rep.facts[f"injected_{label}"]
        return go
    rep.run("inject a SYNTAX error -> build fails, classified 'syntax'",
            inject_compile_error("syntax", "namespace StudioOS.Game { public class Injected { void Foo() { int x = ; } } }\n", "syntax"), log)

    def clear_injected():
        if broken.exists():
            broken.unlink()
            meta = broken.with_name(broken.name + ".meta")
            if meta.exists():
                meta.unlink()
    clear_injected()
    rep.run("inject a MISSING TYPE -> build fails, classified 'missing_reference'",
            inject_compile_error("missing_type", "namespace StudioOS.Game { public class Injected { void Foo() { UndefinedType y = null; } } }\n",
                                 "missing_reference"), log)

    def recover_compile():
        clear_injected()
        r = o.unity_runner.run_build(proj.id, op, task_id=task.id)
        if r.status != "succeeded":
            raise AssertionError(f"rebuild after removing the error: {r.status}: {r.detail}")
        return f"rebuild {r.status}, errors={r.errors}"
    rep.run("remove the injected error -> build succeeds again", recover_compile, log)

    failing = project / "Assets" / "Tests" / "EditMode" / "InjectedFailing.cs"

    def inject_failing_test():
        failing.write_text("using NUnit.Framework;\nnamespace StudioOS.Game.Tests.EditMode { public class InjectedFailing { "
                           "[Test] public void DeliberatelyFails() { Assert.Fail(\"controlled failure\"); } } }\n", encoding="utf-8")
        r = o.unity_runner.run_tests(proj.id, op, "EditMode", task.id)
        if r.status != "failed" or r.test_failed != 1 or "DeliberatelyFails" not in r.detail:
            raise AssertionError(f"expected 1 named failure, got {r.status} failed={r.test_failed}: {r.detail}")
        return {"status": r.status, "tests": [r.test_total, r.test_passed, r.test_failed], "detail": r.detail}
    rep.run("inject a failing test -> run must fail and name it", inject_failing_test, log)

    def recover_tests():
        failing.unlink()
        meta = failing.with_name(failing.name + ".meta")
        if meta.exists():
            meta.unlink()
        r = o.unity_runner.run_tests(proj.id, op, "EditMode", task.id)
        if r.status != "succeeded":
            raise AssertionError(f"{r.status}: {r.detail}")
        return f"{r.test_passed}/{r.test_total} passed"
    rep.run("remove the failing test -> tests pass again", recover_tests, log)

    def audit_check():
        integrity = o.audit.verify_integrity()
        runs = o.unity_runner.runs(proj.id)
        actions = [a.action for a in o.audit.query(action_prefix="unity.", limit=500)]
        rep.facts["unity_runs"] = [{"id": r.id, "kind": r.kind, "status": r.status, "errors": r.errors,
                                    "tests": [r.test_total, r.test_passed, r.test_failed]} for r in runs]
        if not integrity["ok"]:
            raise AssertionError(f"audit chain broken: {integrity}")
        if len(actions) < len(runs):
            raise AssertionError(f"fewer unity audit events ({len(actions)}) than runs ({len(runs)})")
        return {"audit_ok": True, "hashed_events": integrity.get("hashed"), "unity_audit_events": len(actions), "runs": len(runs)}
    rep.run("audit chain and run records", audit_check, log)

    out = {"all_ok": all(s["ok"] for s in rep.steps), "steps": rep.steps, "facts": rep.facts}
    (evidence / "validation_report.json").write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    o.close()
    return out


def _ok(result: dict, key: str) -> Any:
    if not result.get(key):
        raise AssertionError(f"{key} is false: {result}")
    return {k: result[k] for k in result if k != "issues"} | {"issues": result.get("issues", [])[:5]}


def _setup(editor: Path, project: Path, logs: Path) -> str:
    code = _direct_unity(editor, project, logs / "setup.log", "-executeMethod", "StudioOS.Validation.SceneBuilder.Build")
    text = (logs / "setup.log").read_text(encoding="utf-8", errors="replace")
    if code != 0 or "STUDIOOS_SETUP: scene built" not in text:
        tail = "\n".join(text.splitlines()[-25:])
        raise RuntimeError(f"scene setup failed (exit {code}); log tail:\n{tail}")
    return f"exit {code}; " + next(line for line in text.splitlines() if "STUDIOOS_SETUP" in line)


def _smoke(exe: Path, logs: Path) -> dict:
    log_file = logs / "smoke.log"
    proc = subprocess.run([str(exe), "-batchmode", "-nographics", "-studioos-smoke", "-logFile", str(log_file)], shell=False,
                          timeout=180, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          cwd=str(exe.parent))
    text = log_file.read_text(encoding="utf-8", errors="replace")
    lines = [ln.split("STUDIOOS_SMOKE:", 1)[1].strip() for ln in text.splitlines() if "STUDIOOS_SMOKE:" in ln]
    if proc.returncode != 0 or "PASS" not in lines:
        raise AssertionError(f"smoke run failed: exit {proc.returncode}; markers {lines}")
    return {"exit_code": proc.returncode, "markers": lines}


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--workdir", required=True, type=Path, help="empty scratch folder for the project, database, evidence and logs")
    args = ap.parse_args(argv)
    result = validate(args.workdir)
    print(json.dumps({"all_ok": result["all_ok"], "failed": [s["step"] for s in result["steps"] if not s["ok"]]}, indent=2))
    return 0 if result["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
