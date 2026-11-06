"""Evidence-based Unity build records and NUnit test-result ingestion (database only)."""
from __future__ import annotations

import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from ...core.database import transaction, utcnow_iso
from ...core.exceptions import ConfigurationError, ValidationFailed
from ...core.identity import Actor, Permission, actor_name
from ...core.models import UnityBuild, UnityTestRun

MAX_XML_BYTES = 20_000_000
BUILD_STATUSES = ("planned", "failed", "succeeded")


def parse_nunit_results(path: Path) -> dict[str, int]:
    """Parse a Unity Test Framework / NUnit3 TestResult.xml. Rejects DTD/entity declarations."""
    path = Path(path)
    if not path.is_file() or path.stat().st_size > MAX_XML_BYTES:
        raise ValidationFailed(f"test result file missing or too large: {path.name}")
    raw = path.read_bytes()
    if b"<!doctype" in raw[:4096].lower() or b"<!entity" in raw.lower():
        raise ValidationFailed("test result XML must not contain DTD or entity declarations")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise ValidationFailed(f"invalid test result XML: {e}") from e
    if root.tag != "test-run":
        raise ValidationFailed("expected a <test-run> NUnit result document")
    attr = root.attrib
    if all(k in attr for k in ("total", "passed", "failed")):
        total, passed, failed = int(attr["total"]), int(attr["passed"]), int(attr["failed"])
        skipped = int(attr.get("skipped", 0)) + int(attr.get("inconclusive", 0))
    else:
        cases = root.iter("test-case")
        results = [c.attrib.get("result", "") for c in cases]
        total, passed = len(results), sum(r == "Passed" for r in results)
        failed, skipped = sum(r == "Failed" for r in results), sum(r in ("Skipped", "Inconclusive") for r in results)
    return {"total": total, "passed": passed, "failed": failed, "skipped": skipped}


def parse_nunit_failures(path: Path, limit: int = 10) -> list[dict]:
    """Names and (truncated) messages of failed test cases, from a result file that parse_nunit_results accepts."""
    path = Path(path)
    parse_nunit_results(path)                                  # same size/DTD/shape validation first
    root = ET.fromstring(path.read_bytes())
    out = []
    for case in root.iter("test-case"):
        if case.attrib.get("result") == "Failed":
            msg = case.findtext("failure/message") or ""
            out.append({"name": case.attrib.get("fullname") or case.attrib.get("name", "?"), "message": " ".join(msg.split())[:300]})
            if len(out) >= limit:
                break
    return out


class UnityRecords:
    def __init__(self, conn: sqlite3.Connection, tasks, audit=None, identity=None, fs=None, policy=None):
        self.conn, self.tasks, self.audit, self.identity, self.fs = conn, tasks, audit, identity, fs
        self.policy = policy

    def _safe_file(self, raw, suffixes: set[str], max_bytes: int, principal, project_id: int,
                   non_empty: bool = False) -> Path:
        if self.fs is None:
            raise ConfigurationError("UnityRecords has no FileAccessPolicy; file access is disabled")
        if self.policy is None:
            raise ConfigurationError("UnityRecords has no policy engine; file access is disabled")
        return self.policy.resolve_path(principal, "evidence", raw, project_id=project_id, must_be="file",
                                        suffixes=suffixes, max_bytes=max_bytes, non_empty=non_empty)

    def _enforce(self, principal, project_id: int, resource: str) -> None:
        if self.policy is None:
            raise ConfigurationError("UnityRecords has no policy engine; recording is disabled")
        self.policy.enforce("unity", "record_build", principal=principal, project_id=project_id, resource=resource)

    def ingest_test_results(self, project_id: int, xml_path, ingested_by: Actor) -> UnityTestRun:
        self.tasks.get_project(project_id)
        self._enforce(ingested_by, project_id, "tests")
        xml_path = self._safe_file(xml_path, {".xml"}, MAX_XML_BYTES, ingested_by, project_id)
        counts = parse_nunit_results(xml_path)
        with transaction(self.conn):
            cur = self.conn.execute(
                """INSERT INTO unity_test_runs (project_id,source_file,total,passed,failed,skipped,ingested_by,created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (project_id, Path(xml_path).name, counts["total"], counts["passed"], counts["failed"],
                 counts["skipped"], actor_name(ingested_by), utcnow_iso()))
            if self.audit:
                self.audit.log(ingested_by, "unity.tests_ingested", "project", str(project_id),
                               category="unity", details=counts)
        return UnityTestRun(**dict(self.conn.execute("SELECT * FROM unity_test_runs WHERE id=?",
                                                     (cur.lastrowid,)).fetchone()))

    def test_runs(self, project_id: int) -> list[UnityTestRun]:
        return [UnityTestRun(**dict(r)) for r in self.conn.execute(
            "SELECT * FROM unity_test_runs WHERE project_id=? ORDER BY id", (project_id,))]

    def record_build(self, project_id: int, version: str, status: str, recorded_by: Actor,
                     platform: str = "StandaloneWindows64", evidence_path: Optional[str] = None,
                     notes: str = "") -> UnityBuild:
        """Track a build. 'succeeded' requires a VERIFIED human recorder AND an evidence file inside
        the allowed evidence folders (existing, non-empty, .log/.txt/.xml/.json)."""
        self.tasks.get_project(project_id)
        self._enforce(recorded_by, project_id, f"build:{status}")
        if status not in BUILD_STATUSES:
            raise ValidationFailed(f"status must be one of {BUILD_STATUSES}")
        if not version.strip():
            raise ValidationFailed("version required")
        if not actor_name(recorded_by).strip():
            raise ValidationFailed("recorded_by required")
        evidence: Optional[Path] = None
        if status == "succeeded":
            if self.identity is None:
                raise ConfigurationError("UnityRecords has no IdentityService")
            self.identity.require_human(recorded_by, Permission.OPERATE)
            if not evidence_path:
                raise ValidationFailed("a successful build needs an existing, non-empty evidence file "
                                       "(e.g. the Unity build log); nothing is claimed without evidence")
        if evidence_path:
            evidence = self._safe_file(evidence_path, {".log", ".txt", ".xml", ".json"}, 50_000_000,
                                       recorded_by, project_id, non_empty=(status == "succeeded"))
        with transaction(self.conn):
            cur = self.conn.execute(
                """INSERT INTO unity_builds (project_id,version,platform,status,evidence_path,recorded_by,notes,created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (project_id, version.strip(), platform, status, str(evidence or ""), actor_name(recorded_by),
                 notes, utcnow_iso()))
            if self.audit:
                self.audit.log(recorded_by, f"unity.build_{status}", "project", str(project_id),
                               category="unity", details={"version": version, "platform": platform})
        return UnityBuild(**dict(self.conn.execute("SELECT * FROM unity_builds WHERE id=?",
                                                   (cur.lastrowid,)).fetchone()))

    def builds(self, project_id: int) -> list[UnityBuild]:
        return [UnityBuild(**dict(r)) for r in self.conn.execute(
            "SELECT * FROM unity_builds WHERE project_id=? ORDER BY id", (project_id,))]
