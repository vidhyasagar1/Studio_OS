"""Bounded Unity batch-mode execution. Disabled unless BOTH `STUDIOOS_UNITY_EXECUTION_ENABLED=true` and a fixed
`STUDIOOS_UNITY_EDITOR_PATH` are configured. Subprocess rules: no shell, argument arrays only, validated values,
timeout with process-tree termination, controlled working directory, captured output, audit logging.

A run only counts as 'succeeded' when the exit code AND the evidence (non-empty log, expected output / results file,
no compiler errors) agree. Ordinary tests never launch Unity; they substitute `build_argv`."""
from __future__ import annotations

import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from pydantic import BaseModel

from ...core.database import transaction, utcnow_iso
from ...core.exceptions import ConfigurationError, NotFoundError, PermissionDenied, ValidationFailed
from ...core.identity import Permission
from ..unity.csharp import ingest_compiler_log
from ..unity.records import MAX_XML_BYTES, parse_nunit_failures, parse_nunit_results

BUILD_TARGETS = {"StandaloneWindows64": "-buildWindows64Player"}     # Steam/PC target only for now
CONFIGURATIONS = ("Debug", "Release")
TEST_PLATFORMS = ("EditMode", "PlayMode")
_SAFE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
MAX_LOG_BYTES = 50_000_000


class UnityRun(BaseModel):
    id: int
    project_id: int
    kind: str
    unity_version: str = ""
    build_target: str = ""
    configuration: str = ""
    status: str
    started_at: str
    finished_at: Optional[str] = None
    exit_code: Optional[int] = None
    output_path: str = ""
    log_path: str = ""
    test_total: Optional[int] = None
    test_passed: Optional[int] = None
    test_failed: Optional[int] = None
    errors: int = 0
    warnings: int = 0
    detail: str = ""
    requested_by: str
    task_id: Optional[int] = None


class UnityRunner:
    # Only these executable file names may be launched (case-insensitive). Tests substitute a stand-in explicitly.
    allowed_editor_names: tuple[str, ...] = ("unity.exe", "unity")

    def __init__(self, conn: sqlite3.Connection, registry, identity, fs, settings, audit=None, policy=None,
                 tasks=None):
        self.conn, self.registry, self.identity, self.fs = conn, registry, identity, fs
        self.settings, self.audit, self.policy, self.tasks = settings, audit, policy, tasks

    # ----------------------------------------------------------------- status
    def _editor_problem(self) -> Optional[str]:
        """Why the configured executable may not be launched, or None. Allowlist: absolute path, an existing regular
        file with an allowed name, and NOT located inside any folder StudioOS or agents can write to."""
        editor = self.settings.unity_editor_path
        if editor is None:
            return "no Unity editor configured (STUDIOOS_UNITY_EDITOR_PATH)"
        p = Path(editor)
        if not p.is_absolute():
            return "the Unity editor path must be absolute"
        try:
            real = p.resolve(strict=True)
        except (OSError, RuntimeError):
            return "configured Unity editor file not found"
        if not real.is_file():
            return "configured Unity editor path is not a file"
        if real.name.lower() not in self.allowed_editor_names:
            return f"executable name '{real.name}' is not allowlisted (allowed: {', '.join(self.allowed_editor_names)})"
        for kind in ("unity", "evidence", "import"):
            for root in self.fs.roots(kind):
                try:
                    r = Path(root).resolve()
                except (OSError, RuntimeError):
                    continue
                if real == r or r in real.parents:
                    return "the Unity editor must not live inside a project, evidence or import folder"
        return None

    def status(self) -> dict:
        editor = self.settings.unity_editor_path
        problem = self._editor_problem()
        enabled = bool(self.settings.unity_execution_enabled)
        ok = problem is None
        return {"execution_enabled": enabled, "editor_configured": editor is not None, "editor_found": ok,
                "operational": enabled and ok,
                "reason": ("ready" if enabled and ok else
                           "execution disabled (STUDIOOS_UNITY_EXECUTION_ENABLED is not true)" if not enabled else problem)}

    def _require_ready(self) -> Path:
        st = self.status()
        if not st["operational"]:
            raise ConfigurationError(f"Unity execution is not available: {st['reason']}")
        return Path(self.settings.unity_editor_path).resolve()

    # ------------------------------------------------------------------ paths
    def _run_dir(self, project_id: int, run_id: int) -> Path:
        roots = self.fs.roots("evidence")
        if not roots:
            raise ConfigurationError("no evidence folder is configured for Unity run output")
        d = Path(roots[0]).resolve() / "unity_runs" / str(project_id) / str(run_id)
        d.mkdir(parents=True, exist_ok=True)
        return self.fs.resolve("evidence", str(d), must_be="dir")

    # ------------------------------------------------------------------- argv
    def build_argv(self, editor: Path, project_path: Path, kind: str, run_dir: Path, *, target: str = "",
                   test_platform: str = "EditMode") -> list[str]:
        """The exact argument list. Only fixed flags and values validated against allowlists are used; the project
        and output paths come from the registry/run directory, never from free text."""
        log = run_dir / "unity.log"
        base = [str(editor), "-batchmode", "-nographics", "-quit", "-projectPath", str(project_path),
                "-logFile", str(log)]
        if kind == "build":
            flag = BUILD_TARGETS.get(target)
            if flag is None:
                raise ValidationFailed(f"build target must be one of {sorted(BUILD_TARGETS)}")
            return base + [flag, str(run_dir / "build" / "Game.exe")]
        if kind == "test":
            if test_platform not in TEST_PLATFORMS:
                raise ValidationFailed(f"test platform must be one of {TEST_PLATFORMS}")
            # -runTests must not be combined with -quit
            return [a for a in base if a != "-quit"] + ["-runTests", "-testPlatform", test_platform,
                                                          "-testResults", str(run_dir / "TestResult.xml")]
        raise ValidationFailed("unknown run kind")

    # ------------------------------------------------------------------- runs
    def _authorize(self, principal, project_id: int):
        p = self.identity.require_human(principal, Permission.OPERATE)
        if self.policy is not None:
            self.policy.enforce("unity", "execute", principal=p, project_id=project_id)
        return p

    def _insert(self, project_id, kind, version, target, config, who, task_id) -> int:
        with transaction(self.conn):
            cur = self.conn.execute(
                """INSERT INTO unity_runs (project_id,kind,unity_version,build_target,configuration,started_at,
                   requested_by,task_id) VALUES (?,?,?,?,?,?,?,?)""",
                (project_id, kind, version, target, config, utcnow_iso(), getattr(who, "id", str(who)), task_id))
            if self.audit:
                self.audit.log(who, f"unity.{kind}_started", "project", str(project_id), category="unity",
                               project_id=project_id, details={"run_id": cur.lastrowid, "target": target, "task_id": task_id})
        return cur.lastrowid

    def get(self, run_id: int) -> UnityRun:
        r = self.conn.execute("SELECT * FROM unity_runs WHERE id=?", (run_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"unity run {run_id} not found")
        return UnityRun(**dict(r))

    def recover_interrupted(self) -> list[int]:
        """After a restart no Unity process of ours is being waited on: runs still 'running' are closed as failed
        ('running' is the only state the immutability trigger lets us change). The process may have left partial
        output; it is never counted as a success."""
        ids = [r[0] for r in self.conn.execute("SELECT id FROM unity_runs WHERE status='running'")]
        for rid in ids:
            with transaction(self.conn):
                self.conn.execute("UPDATE unity_runs SET status='failed', finished_at=?, detail=? WHERE id=? AND status='running'",
                                  (utcnow_iso(), "interrupted by a restart; outcome unknown, not recorded as success", rid))
                if self.audit:
                    self.audit.log("system:recovery", "unity.run_interrupted", "unity_run", str(rid), category="recovery",
                                   result="failure", details={"run_id": rid})
        return ids

    def runs(self, project_id: int, kind: Optional[str] = None) -> list[UnityRun]:
        q, a = "SELECT * FROM unity_runs WHERE project_id=?", [project_id]
        if kind:
            q, a = q + " AND kind=?", a + [kind]
        return [UnityRun(**dict(r)) for r in self.conn.execute(q + " ORDER BY id", a)]

    def run_build(self, project_id: int, principal, target: str = "StandaloneWindows64",
                  configuration: str = "Release", task_id: Optional[int] = None) -> UnityRun:
        if configuration not in CONFIGURATIONS:
            raise ValidationFailed(f"configuration must be one of {CONFIGURATIONS}")
        return self._execute("build", project_id, principal, target, configuration, task_id)

    def run_tests(self, project_id: int, principal, platform: str = "EditMode",
                  task_id: Optional[int] = None) -> UnityRun:
        return self._execute("test", project_id, principal, "", platform, task_id)

    def _check_task(self, project_id: int, task_id) -> None:
        """Every run belongs to a task of the SAME project that is still open."""
        if task_id is None:
            raise ValidationFailed("a Unity run must be tied to a task (task_id)")
        if self.tasks is None:
            raise ConfigurationError("UnityRunner has no TaskManager")
        task = self.tasks.get_task(task_id)
        if task.project_id != project_id:
            raise PermissionDenied("that task belongs to a different project")
        if task.archived_at or task.status.value in ("completed", "cancelled"):
            raise ValidationFailed(f"task {task_id} is {'archived' if task.archived_at else task.status.value}")

    def _execute(self, kind, project_id, principal, target, config, task_id) -> UnityRun:
        p = self._authorize(principal, project_id)
        editor = self._require_ready()
        self._check_task(project_id, task_id)
        rec = self.registry.get(project_id)
        root = self.registry._resolved(project_id)          # re-validated against approved roots every time
        if rec.status != "valid":
            raise ValidationFailed(f"the registered Unity project is '{rec.status}'; inspect it and fix errors first")
        if kind == "build":
            cfg = self.registry.validate_build_configuration(project_id)
            if not cfg["buildable"]:
                problems = "; ".join(i["message"] for i in cfg["issues"] if i["severity"] == "error")
                raise ValidationFailed(f"build configuration is not valid: {problems}")
        run_id = self._insert(project_id, kind, rec.editor_version, target, config, p, task_id)
        run_dir = self._run_dir(project_id, run_id)
        try:
            argv = self.build_argv(editor, root, kind, run_dir, target=target,
                                   test_platform=config if kind == "test" else "EditMode")
        except ValidationFailed as e:
            self._finish(run_id, "failed", None, detail=str(e), who=p)
            raise
        exit_code, timed_out, note = self._spawn(argv, run_dir)
        return self._evaluate(run_id, kind, run_dir, exit_code, timed_out, note, p)

    def _spawn(self, argv: list[str], run_dir: Path) -> tuple[Optional[int], bool, str]:
        """No shell, fixed cwd, timeout, tree kill. Returns (exit_code, timed_out, note)."""
        timeout = float(self.settings.unity_run_timeout_seconds)
        out = run_dir / "process_output.txt"
        try:
            with open(out, "wb") as sink:
                proc = subprocess.Popen(argv, shell=False, cwd=str(run_dir), stdin=subprocess.DEVNULL,
                                        stdout=sink, stderr=subprocess.STDOUT)
                try:
                    return proc.wait(timeout=timeout), False, ""
                except subprocess.TimeoutExpired:
                    self._terminate(proc)
                    return None, True, f"timed out after {timeout:g}s; process tree terminated"
        except OSError as e:
            return None, False, f"could not start the process: {type(e).__name__}"

    @staticmethod
    def _terminate(proc: subprocess.Popen) -> None:
        if sys.platform == "win32":
            try:   # terminate our own child's process tree (argument list, no shell)
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], shell=False, timeout=15,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            except (OSError, subprocess.SubprocessError):
                pass
        proc.kill()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            pass

    def _evaluate(self, run_id, kind, run_dir: Path, exit_code, timed_out, note, who) -> UnityRun:
        if timed_out:
            return self._finish(run_id, "timed_out", None, detail=note, who=who, log=self._log(run_dir))
        if exit_code is None:
            return self._finish(run_id, "failed", None, detail=note, who=who)
        log = self._log(run_dir)
        diag = {"error_count": 0, "warning_count": 0}
        if log and log.stat().st_size <= MAX_LOG_BYTES:
            diag = ingest_compiler_log(log.read_text(encoding="utf-8", errors="replace"))
        extra = {"errors": diag["error_count"], "warnings": diag["warning_count"]}
        if diag.get("marker") == "failure" and exit_code == 0:
            return self._finish(run_id, "failed", exit_code, who=who, log=log, **extra,
                                detail="exit code 0 but the Unity log reports a build failure")
        cats = {k: v for k, v in diag.get("by_category", {}).get("errors", {}).items()}
        if kind == "test" and exit_code == 2:
            # Unity exits with 2 when the run finished but tests failed: read the result file so the counts and the names of the
            # failing tests are recorded, instead of only "exit code 2".
            xml = run_dir / "TestResult.xml"
            try:
                counts = parse_nunit_results(xml)
            except ValidationFailed:
                counts = None
            if counts is not None and counts["failed"] > 0:
                names = ", ".join(f["name"] for f in parse_nunit_failures(xml, 5))
                return self._finish(run_id, "failed", exit_code, who=who, log=log, tests=counts, output=str(xml), **extra,
                                    detail=f"{counts['passed']}/{counts['total']} passed, {counts['failed']} failed; failing: {names}")
        if exit_code != 0:
            return self._finish(run_id, "failed", exit_code, detail=f"exit code {exit_code}"
                                + (f"; compiler errors by category {cats}" if cats else ""), who=who, log=log, **extra)
        if kind == "build":
            exe = run_dir / "build" / "Game.exe"
            if log is None:
                return self._finish(run_id, "evidence_missing", exit_code, who=who, **extra,
                                    detail="exit code 0 but no non-empty build log: not recorded as successful")
            if not exe.is_file() or exe.stat().st_size == 0:
                return self._finish(run_id, "evidence_missing", exit_code, who=who, log=log, **extra,
                                    detail="exit code 0 but the expected build output is missing or empty")
            if diag["error_count"]:
                return self._finish(run_id, "failed", exit_code, who=who, log=log, output=str(exe), **extra,
                                    detail=f"{diag['error_count']} compiler error(s) in the log; by category {cats}")
            return self._finish(run_id, "succeeded", exit_code, who=who, log=log, output=str(exe), **extra,
                                detail="exit code 0, log and output file present, no compiler errors")
        xml = run_dir / "TestResult.xml"
        if not xml.is_file() or xml.stat().st_size == 0 or xml.stat().st_size > MAX_XML_BYTES:
            return self._finish(run_id, "evidence_missing", exit_code, who=who, log=log, **extra,
                                detail="exit code 0 but no usable test result file")
        try:
            counts = parse_nunit_results(xml)
        except ValidationFailed as e:
            return self._finish(run_id, "evidence_missing", exit_code, who=who, log=log, **extra,
                                detail=f"test result file rejected: {e}")
        status = "succeeded" if counts["failed"] == 0 and counts["total"] > 0 else "failed"
        names = ""
        if counts["failed"]:
            names = "; failing: " + ", ".join(f["name"] for f in parse_nunit_failures(xml, 5))
        return self._finish(run_id, status, exit_code, who=who, log=log, tests=counts, output=str(xml), **extra,
                            detail=f"{counts['passed']}/{counts['total']} passed, {counts['failed']} failed{names}")

    @staticmethod
    def _log(run_dir: Path) -> Optional[Path]:
        f = run_dir / "unity.log"
        return f if f.is_file() and f.stat().st_size > 0 else None

    def _finish(self, run_id, status, exit_code, *, who, detail="", log: Optional[Path] = None, output="",
                tests: Optional[dict] = None, errors=0, warnings=0) -> UnityRun:
        t = tests or {}
        with transaction(self.conn):
            self.conn.execute(
                """UPDATE unity_runs SET status=?, finished_at=?, exit_code=?, output_path=?, log_path=?, detail=?,
                   test_total=?, test_passed=?, test_failed=?, errors=?, warnings=? WHERE id=?""",
                (status, utcnow_iso(), exit_code, output, str(log or ""), detail, t.get("total"), t.get("passed"),
                 t.get("failed"), errors, warnings, run_id))
            r = self.get(run_id)
            if self.audit:
                self.audit.log(who, f"unity.{r.kind}_{status}", "project", str(r.project_id), category="unity",
                               project_id=r.project_id, result="success" if status == "succeeded" else "failure",
                               details={"run_id": run_id, "task_id": r.task_id, "detail": detail})
        return self.get(run_id)
