"""Quality gates with MEASURABLE criteria computed from persisted evidence (deliverables, assets, Unity runs).
A gate passes only when every criterion passes; evaluation never trusts task status alone. Agents cannot evaluate."""
from __future__ import annotations

import json
import sqlite3
from typing import Callable, Optional

from pydantic import BaseModel

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import PermissionDenied, ValidationFailed
from ..core.identity import Permission, PrincipalType

Result = tuple[bool, str]
PREREQ_GATES = ("design_completeness", "technical_design_review", "build_validation", "qa_acceptance")


class GateRecord(BaseModel):
    id: int
    project_id: int
    gate_type: str
    status: str
    criteria: list = []
    results: list = []
    evaluated_by: Optional[str] = None
    evaluated_at: Optional[str] = None


class QualityService:
    policy = None

    def _gate(self, cap: str, principal, project_id: int):
        """Project capability check through the central policy engine (default deny, audited)."""
        if self.policy is None:
            raise PermissionDenied("policy engine is not configured: refusing the action")
        return self.policy.enforce("production", cap, principal=principal, project_id=project_id)
    def __init__(self, conn: sqlite3.Connection, identity, audit=None):
        self.conn, self.identity, self.audit = conn, identity, audit
        self.gates: dict[str, list[tuple[str, str, Callable[[int, dict], Result]]]] = {
            "design_completeness": [
                ("gdd_approved", "an approved game design document exists", self._approved("game_design_document")),
                ("design_has_content", "approved design is not empty (min 200 characters)",
                 self._min_len("game_design_document", 200))],
            "technical_design_review": [
                ("tdd_approved", "an approved technical design document exists",
                 self._approved("technical_design_document"))],
            "asset_validation": [
                ("no_unverified_files", "every imported/reviewed/approved asset has a verified file",
                 self._assets_verified),
                ("no_rejected_open", "no rejected assets remain in the manifest", self._no_rejected),
                ("min_approved_assets", "at least min_approved approved assets (param, default 1)",
                 self._min_approved)],
            "code_review": [
                ("code_proposals_reviewed", "no code proposal is left in draft or review", self._code_reviewed)],
            "build_validation": [
                ("latest_build_succeeded", "latest Unity build run is 'succeeded' with evidence", self._build_ok),
                ("zero_compiler_errors", "latest build has 0 compiler errors", self._build_clean)],
            "qa_acceptance": [
                ("latest_tests_pass", "latest Unity test run has no failures and >= min_tests tests (default 1)",
                 self._tests_ok),
                ("qa_report_approved", "an approved QA report exists", self._approved("qa_report"))],
            "release_readiness": [],      # composite of PREREQ_GATES
        }

    def _approved(self, dtype: str):
        def check(pid, params) -> Result:
            n = self.conn.execute("SELECT COUNT(*) FROM deliverables WHERE project_id=? AND type=? AND status='approved'",
                                  (pid, dtype)).fetchone()[0]
            return n > 0, f"{n} approved '{dtype}' deliverable(s)"
        return check

    def _min_len(self, dtype: str, n: int):
        def check(pid, params) -> Result:
            r = self.conn.execute(
                """SELECT length(v.content) FROM deliverables d JOIN deliverable_versions v
                   ON v.deliverable_id=d.id AND v.version=d.approved_version
                   WHERE d.project_id=? AND d.type=? AND d.status='approved' ORDER BY d.id DESC LIMIT 1""",
                (pid, dtype)).fetchone()
            return (r is not None and r[0] >= n), f"approved content length {r[0] if r else 0} (need >= {n})"
        return check

    def _count(self, sql, pid) -> int:
        return self.conn.execute(sql, (pid,)).fetchone()[0]

    def _assets_verified(self, pid, params) -> Result:
        n = self._count("SELECT COUNT(*) FROM project_assets WHERE project_id=? AND file_verified=0 AND status IN "
                        "('imported','reviewed','approved')", pid)
        return n == 0, f"{n} asset(s) claim import without a verified file"

    def _no_rejected(self, pid, params) -> Result:
        n = self._count("SELECT COUNT(*) FROM project_assets WHERE project_id=? AND status='rejected'", pid)
        return n == 0, f"{n} rejected asset(s)"

    def _min_approved(self, pid, params) -> Result:
        need = int(params.get("min_approved", 1))
        n = self._count("SELECT COUNT(*) FROM project_assets WHERE project_id=? AND status='approved'", pid)
        return n >= need, f"{n} approved asset(s) (need >= {need})"

    def _code_reviewed(self, pid, params) -> Result:
        n = self._count("SELECT COUNT(*) FROM deliverables WHERE project_id=? AND type='code_proposal' AND status "
                        "IN ('draft','in_review','revision')", pid)
        return n == 0, f"{n} unreviewed code proposal(s)"

    def _latest_run(self, pid, kind):
        return self.conn.execute("SELECT * FROM unity_runs WHERE project_id=? AND kind=? ORDER BY id DESC LIMIT 1",
                                 (pid, kind)).fetchone()

    def _build_ok(self, pid, params) -> Result:
        r = self._latest_run(pid, "build")
        return (r is not None and r["status"] == "succeeded"), f"latest build: {r['status'] if r else 'none'}"

    def _build_clean(self, pid, params) -> Result:
        r = self._latest_run(pid, "build")
        return (r is not None and r["status"] == "succeeded" and r["errors"] == 0), \
            f"compiler errors in latest build: {r['errors'] if r else 'n/a'}"

    def _tests_ok(self, pid, params) -> Result:
        need = int(params.get("min_tests", 1))
        r = self._latest_run(pid, "test")
        ok = (r is not None and r["status"] == "succeeded" and (r["test_failed"] or 0) == 0
              and (r["test_total"] or 0) >= need)
        return ok, (f"latest tests: {r['test_passed']}/{r['test_total']} passed, {r['test_failed']} failed"
                    if r else "no test run recorded")

    def gate_types(self) -> list[str]:
        return list(self.gates)

    def _known(self, gate_type: str) -> None:
        if gate_type not in self.gates:
            raise ValidationFailed(f"gate must be one of {list(self.gates)}")

    def describe(self, gate_type: str) -> list[dict]:
        self._known(gate_type)
        if gate_type == "release_readiness":
            return [{"id": f"gate_{g}", "description": f"gate '{g}' has passed"} for g in PREREQ_GATES]
        return [{"id": c, "description": d} for c, d, _ in self.gates[gate_type]]

    def evaluate(self, project_id: int, gate_type: str, principal, params: Optional[dict] = None) -> GateRecord:
        p = self.identity.verify(principal)
        if p.type is PrincipalType.AGENT:
            raise PermissionDenied("agents cannot evaluate quality gates")
        if p.type is PrincipalType.HUMAN:
            self.identity.require_human(p, Permission.OPERATE)
        self._known(gate_type)
        self._gate("operate", p, project_id)
        params = params or {}
        results = []
        if gate_type == "release_readiness":
            for g in PREREQ_GATES:
                r = self.conn.execute("SELECT status FROM quality_gates WHERE project_id=? AND gate_type=?",
                                      (project_id, g)).fetchone()
                results.append({"id": f"gate_{g}", "description": f"gate '{g}' has passed",
                                "passed": bool(r and r["status"] == "passed"),
                                "detail": r["status"] if r else "not evaluated"})
        else:
            for cid, desc, fn in self.gates[gate_type]:
                ok, detail = fn(project_id, params)
                results.append({"id": cid, "description": desc, "passed": bool(ok), "detail": detail})
        status = "passed" if results and all(r["passed"] for r in results) else "failed"
        with transaction(self.conn):
            self.conn.execute(
                """INSERT INTO quality_gates (project_id,gate_type,criteria,status,results,evaluated_by,evaluated_at,created_at)
                   VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(project_id,gate_type) DO UPDATE SET status=excluded.status,
                   results=excluded.results, criteria=excluded.criteria, evaluated_by=excluded.evaluated_by,
                   evaluated_at=excluded.evaluated_at""",
                (project_id, gate_type, json.dumps(self.describe(gate_type)), status, json.dumps(results), p.id,
                 utcnow_iso(), utcnow_iso()))
            if self.audit:
                self.audit.log(p, f"quality.gate_{status}", "project", str(project_id), category="production",
                               project_id=project_id, result="success" if status == "passed" else "failure",
                               details={"gate": gate_type})
        return self.get(project_id, gate_type)

    def get(self, project_id: int, gate_type: str) -> GateRecord:
        r = self.conn.execute("SELECT * FROM quality_gates WHERE project_id=? AND gate_type=?",
                              (project_id, gate_type)).fetchone()
        if r is None:
            return GateRecord(id=0, project_id=project_id, gate_type=gate_type, status="pending",
                              criteria=self.describe(gate_type))
        d = dict(r)
        d["criteria"], d["results"] = json.loads(d["criteria"]), json.loads(d["results"])
        return GateRecord(**{k: d[k] for k in GateRecord.model_fields})

    def status(self, project_id: int) -> list[GateRecord]:
        return [self.get(project_id, g) for g in self.gates]
