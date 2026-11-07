"""Unity project registry and asset manifest. Registers only StudioOS-managed projects inside approved roots."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Optional

from pydantic import BaseModel

from ...core.database import transaction, utcnow_iso
from ...core.exceptions import ConflictError, NotFoundError, PermissionDenied, ValidationFailed
from ...core.identity import Actor, Permission, PrincipalType, actor_name
from . import project as unity
from . import csharp

ASSET_STATUSES = ("planned", "requested", "in_production", "imported", "reviewed", "approved", "rejected")
# forward-only production path; rejection is possible after review states, re-opening goes back to in_production
ASSET_TRANSITIONS = {
    "planned": {"requested", "in_production", "rejected"},
    "requested": {"in_production", "rejected"},
    "in_production": {"imported", "rejected"},
    "imported": {"reviewed", "in_production", "rejected"},
    "reviewed": {"approved", "rejected", "in_production"},
    "approved": set(),
    "rejected": {"planned"},
}
HUMAN_ONLY_STATUSES = {"reviewed", "approved", "rejected"}
MAX_INSPECTION_JSON = 200_000


class UnityProjectRecord(BaseModel):
    id: int
    project_id: int
    path: str
    editor_version: str
    status: str
    owner: str
    health: str
    health_detail: str = ""
    inspection: dict = {}
    registered_at: str
    last_inspected_at: Optional[str] = None


class ProjectAsset(BaseModel):
    id: int
    project_id: int
    name: str
    asset_type: str
    location: str = ""
    source: str = ""
    version: str = "1"
    status: str
    review_state: str
    tasks: list = []
    usage_refs: list = []
    file_verified: bool = False
    created_by: str
    created_at: str
    updated_at: str


class UnityRegistry:
    def __init__(self, conn: sqlite3.Connection, tasks, identity, fs, audit=None, policy=None):
        self.conn, self.tasks, self.identity, self.fs, self.audit = conn, tasks, identity, fs, audit
        self.policy = policy

    def _enforce(self, action: str, principal, project_id: int, resource: str = ""):
        if self.policy is not None:
            self.policy.enforce("unity", action, principal=principal, project_id=project_id, resource=resource)

    # --------------------------------------------------------------- registry
    @staticmethod
    def _rec(row) -> UnityProjectRecord:
        d = dict(row)
        d["inspection"] = json.loads(d["inspection"] or "{}")
        return UnityProjectRecord(**d)

    def get(self, project_id: int) -> UnityProjectRecord:
        r = self.conn.execute("SELECT * FROM unity_projects WHERE project_id=?", (project_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"no Unity project registered for project {project_id}")
        return self._rec(r)

    def find(self, project_id: int) -> Optional[UnityProjectRecord]:
        try:
            return self.get(project_id)
        except NotFoundError:
            return None

    def list(self) -> list[UnityProjectRecord]:
        return [self._rec(r) for r in self.conn.execute("SELECT * FROM unity_projects ORDER BY id")]

    def register(self, project_id: int, raw_path: str, principal) -> UnityProjectRecord:
        """Register ONE Unity project for a StudioOS project. The folder must resolve (links followed) inside an
        approved Unity root, be a real Unity project, and not overlap another registered project."""
        p = self.identity.require_human(principal, Permission.OPERATE)
        self.tasks.get_project(project_id)
        self._enforce("register", p, project_id)
        real = self.fs.resolve("unity", raw_path, must_be="dir")
        if unity.detect_unity_project(real) is None:
            raise ValidationFailed("not a Unity project (needs Assets/ and ProjectSettings/ProjectVersion.txt)")
        for other in self.list():
            o = Path(other.path)
            if o == real or o in real.parents or real in o.parents:
                raise ConflictError("this folder overlaps a Unity project that is already registered "
                                    f"(project {other.project_id})")
        if self.find(project_id) is not None:
            raise ConflictError(f"project {project_id} already has a registered Unity project")
        info = unity.detect_unity_project(real)
        with transaction(self.conn):
            self.conn.execute(
                "INSERT INTO unity_projects (project_id,path,editor_version,owner,registered_at) VALUES (?,?,?,?,?)",
                (project_id, str(real), info.editor_version, p.id, utcnow_iso()))
            self.conn.execute("UPDATE projects SET unity_path=? WHERE id=?", (str(real), project_id))
            if self.audit:
                self.audit.log(p, "unity.registered", "project", str(project_id), category="unity",
                               project_id=project_id, details={"editor_version": info.editor_version})
        return self.get(project_id)

    def _resolved(self, project_id: int) -> Path:
        """The registered path, re-validated against the approved roots on every use."""
        rec = self.get(project_id)
        return self.fs.resolve("unity", rec.path, must_be="dir")

    def inspect(self, project_id: int, principal) -> UnityProjectRecord:
        """Read-only inspection. Stores the result and the health verdict; never modifies the Unity project."""
        p = self.identity.require_human(principal, Permission.OPERATE)
        self._enforce("inspect", p, project_id)
        rec = self.get(project_id)
        try:
            root = self._resolved(project_id)
        except (ValidationFailed, PermissionDenied) as e:
            self._store(project_id, rec.editor_version, "missing", "error", str(e), {}, p)
            return self.get(project_id)
        report = unity.validate_project(root)
        info = unity.detect_unity_project(root)
        inv = csharp.inventory(root)
        data = {
            "validation": [{"severity": i.severity, "message": i.message} for i in report.issues],
            "build_configuration": unity.build_configuration(root),
            "scenes": unity.scene_manifest(root),
            "assets": unity.asset_manifest(root),
            "source": unity.inspect_source_structure(root),
            "packages": self._packages(root),
            "csharp": {k: v for k, v in inv.items() if k != "scripts"}
                      | {"scripts": [{"path": s["path"], "types": [t["name"] for t in s["types"]]}
                                     for s in inv["scripts"][:500]]},
        }
        errors = [i for i in report.issues if i.severity == "error"]
        warns = [i for i in report.issues if i.severity == "warning"]
        naming = inv.get("naming_warnings", [])
        health = "error" if errors else ("warning" if warns or naming else "ok")
        detail = "; ".join([i.message for i in (errors + warns)[:5]] + naming[:2])
        self._store(project_id, info.editor_version if info else "unknown",
                    "valid" if report.valid else "invalid", health, detail, data, p)
        return self.get(project_id)

    @staticmethod
    def _packages(root: Path) -> dict:
        f = root / "Packages" / "manifest.json"
        if not f.is_file() or f.stat().st_size > 1_000_000:
            return {}
        try:
            deps = json.loads(f.read_text(encoding="utf-8", errors="replace")).get("dependencies", {})
            return {str(k): str(v) for k, v in list(deps.items())[:300]}
        except (ValueError, AttributeError):
            return {}

    def _store(self, project_id, version, status, health, detail, data, p) -> None:
        blob = json.dumps(data)
        if len(blob) > MAX_INSPECTION_JSON:
            data = {"truncated": True, "note": "inspection too large to store in full"}
            blob = json.dumps(data)
        with transaction(self.conn):
            self.conn.execute(
                """UPDATE unity_projects SET editor_version=?, status=?, health=?, health_detail=?, inspection=?,
                   last_inspected_at=? WHERE project_id=?""",
                (version, status, health, detail, blob, utcnow_iso(), project_id))
            if self.audit:
                self.audit.log(p, "unity.inspected", "project", str(project_id), category="unity",
                               project_id=project_id, details={"status": status, "health": health})

    # ----------------------------------------------------------------- assets
    @staticmethod
    def _asset(row) -> ProjectAsset:
        d = dict(row)
        for k in ("tasks", "usage_refs"):
            d[k] = json.loads(d[k] or "[]")
        d["file_verified"] = bool(d["file_verified"])
        return ProjectAsset(**d)

    def get_asset(self, asset_id: int) -> ProjectAsset:
        r = self.conn.execute("SELECT * FROM project_assets WHERE id=?", (asset_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"asset {asset_id} not found")
        return self._asset(r)

    def assets(self, project_id: int, status: Optional[str] = None) -> list[ProjectAsset]:
        q, a = "SELECT * FROM project_assets WHERE project_id=?", [project_id]
        if status:
            q, a = q + " AND status=?", a + [status]
        return [self._asset(r) for r in self.conn.execute(q + " ORDER BY id", a)]

    def add_asset(self, project_id: int, name: str, asset_type: str, actor, source: str = "",
                  task_ids: Optional[list[int]] = None) -> ProjectAsset:
        """Planning entry (verified principal required). Listing an asset never means the file exists: it starts as
        'planned', unverified."""
        self.tasks.get_project(project_id)
        self._enforce("asset_update", actor, project_id, name)
        if not name.strip() or not asset_type.strip():
            raise ValidationFailed("asset name and type are required")
        try:
            with transaction(self.conn):
                cur = self.conn.execute(
                    """INSERT INTO project_assets (project_id,name,asset_type,source,tasks,created_by,created_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (project_id, name.strip(), asset_type.strip(), source, json.dumps(task_ids or []),
                     actor_name(actor), utcnow_iso(), utcnow_iso()))
                if self.audit:
                    self.audit.log(actor, "asset.planned", "asset", str(cur.lastrowid), category="unity",
                                   project_id=project_id, details={"name": name.strip(), "type": asset_type.strip()})
        except sqlite3.IntegrityError:
            raise ConflictError(f"asset '{name.strip()}' already exists in project {project_id}") from None
        return self.get_asset(cur.lastrowid)

    def set_asset_status(self, asset_id: int, new: str, actor, location: Optional[str] = None,
                         note: str = "") -> ProjectAsset:
        if new not in ASSET_STATUSES:
            raise ValidationFailed(f"status must be one of {ASSET_STATUSES}")
        a = self.get_asset(asset_id)
        self._enforce("asset_update", actor, a.project_id, a.name)
        if new not in ASSET_TRANSITIONS[a.status]:
            raise ValidationFailed(f"asset cannot move from '{a.status}' to '{new}'")
        who = actor
        if new in HUMAN_ONLY_STATUSES:
            who = self.identity.require_human(actor, Permission.REVIEW_TASKS)
        else:
            self.identity.verify(actor)
        verified, loc = a.file_verified, a.location
        if new == "imported":
            if not location:
                raise ValidationFailed("importing needs the asset file location inside the registered Unity project")
            loc = self._verify_asset_file(a.project_id, location)
            verified = True
        review = {"imported": "pending", "reviewed": "pending", "approved": "approved", "rejected": "rejected"}.get(
            new, a.review_state if new != "in_production" else "none")
        if new == "approved" and not a.file_verified:
            raise ValidationFailed("an asset cannot be approved before its file was verified as imported")
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE project_assets SET status=?, location=?, file_verified=?, review_state=?, updated_at=? WHERE id=?",
                (new, loc, int(verified), review, utcnow_iso(), asset_id))
            if self.audit:
                self.audit.log(who, f"asset.{new}", "asset", str(asset_id), category="unity",
                               project_id=a.project_id, details={"from": a.status, "note": note})
        return self.get_asset(asset_id)

    def _verify_asset_file(self, project_id: int, location: str) -> str:
        root = self._resolved(project_id)
        raw = Path(location)
        cand = (raw if raw.is_absolute() else root / raw)
        # must resolve inside THIS project's registered folder (not just any Unity root)
        real = self.fs.resolve("unity", str(cand), must_be="file")
        if root != real and root not in real.parents:
            raise PermissionDenied("asset file is outside this project's registered Unity folder")
        return real.relative_to(root).as_posix()

    def add_usage_reference(self, asset_id: int, ref: str, actor) -> ProjectAsset:
        a = self.get_asset(asset_id)
        self._enforce("asset_update", actor, a.project_id, a.name)
        if not ref.strip():
            raise ValidationFailed("reference required")
        refs = a.usage_refs + ([ref.strip()] if ref.strip() not in a.usage_refs else [])
        with transaction(self.conn):
            self.conn.execute("UPDATE project_assets SET usage_refs=?, updated_at=? WHERE id=?",
                              (json.dumps(refs), utcnow_iso(), asset_id))
        return self.get_asset(asset_id)

    def reconcile_assets(self, project_id: int) -> dict:
        """Compare manifest entries claiming a file against the disk; report (never fix) mismatches."""
        root = self._resolved(project_id)
        missing = [a.name for a in self.assets(project_id)
                   if a.file_verified and not (root / a.location).is_file()]
        return {"checked": len(self.assets(project_id)), "missing_on_disk": missing}

    # ------------------------------------------------- build configuration + asset validation
    def validate_build_configuration(self, project_id: int) -> dict:
        """Read-only check that a build can plausibly start. 'error' issues block StudioOS from launching a build;
        'warning' issues are reported. Never modifies Unity settings."""
        root = self._resolved(project_id)
        cfg = unity.build_configuration(root)
        issues: list[dict] = []

        def add(sev, msg):
            issues.append({"severity": sev, "message": msg})

        info = unity.detect_unity_project(root)
        if info is None or not info.editor_version.startswith(unity.TARGET_SERIES):
            add("error", f"editor version {info.editor_version if info else 'unknown'} is not in the "
                         f"{unity.TARGET_SERIES}.x LTS series")
        enabled = [s for s in cfg["scenes"] if s["enabled"]]
        if not cfg["scenes"]:
            add("error", "no scenes in EditorBuildSettings: a player build would be empty")
        elif not enabled:
            add("error", "every scene in EditorBuildSettings is disabled")
        seen = set()
        for s in cfg["scenes"]:
            if s["path"] in seen:
                add("warning", f"scene listed twice: {s['path']}")
            seen.add(s["path"])
            if not s["path"].startswith("Assets/") or ".." in s["path"]:
                add("error", f"scene path is outside Assets/: {s['path']}")
            elif not (root / s["path"]).is_file():
                add("error" if s["enabled"] else "warning", f"scene file missing on disk: {s['path']}")
        if not cfg["product_name"]:
            add("warning", "productName is not set")
        if not cfg["company_name"]:
            add("warning", "companyName is not set")
        version = (cfg["bundle_version"] or "").strip()
        if not version:
            add("warning", "bundleVersion is not set")
        elif not re.match(r"^\d+(\.\d+){1,3}$", version):
            add("warning", f"bundleVersion '{version}' is not numeric (expected like 1.0.0)")
        if not (root / "Packages" / "manifest.json").is_file():
            add("warning", "Packages/manifest.json is missing")
        return {"buildable": not any(i["severity"] == "error" for i in issues), "issues": issues,
                "enabled_scenes": len(enabled)}

    def validate_assets(self, project_id: int) -> dict:
        """Read-only asset hygiene: missing .meta files, duplicate GUIDs (a classic source of broken references),
        empty files, and manifest entries whose file vanished. Reports; never fixes."""
        root = self._resolved(project_id)
        assets = root / "Assets"
        guids: dict[str, list[str]] = {}
        missing_meta, empty = [], []
        for f in unity._walk(assets):
            rel = f.relative_to(root).as_posix()
            if f.suffix == ".meta":
                try:
                    text = f.read_text(encoding="utf-8", errors="replace")[:2000]
                except OSError:
                    continue
                m = re.search(r"^guid:\s*([0-9a-fA-F]{32})\s*$", text, re.M)
                if m:
                    guids.setdefault(m.group(1).lower(), []).append(rel)
                continue
            if f.stat().st_size == 0 and f.suffix not in (".keep", ".gitkeep"):
                empty.append(rel)
            if not f.with_name(f.name + ".meta").exists():
                missing_meta.append(rel)
        duplicates = {g: paths for g, paths in guids.items() if len(paths) > 1}
        recon = self.reconcile_assets(project_id)
        issues = (
            [{"severity": "error", "message": f"duplicate GUID {g}: {', '.join(p)}"} for g, p in duplicates.items()]
            + [{"severity": "error", "message": f"manifest asset missing on disk: {n}"} for n in recon["missing_on_disk"]]
            + [{"severity": "warning", "message": f"no .meta file: {p}"} for p in missing_meta[:200]]
            + [{"severity": "warning", "message": f"empty file: {p}"} for p in empty[:200]])
        return {"valid": not any(i["severity"] == "error" for i in issues), "issues": issues,
                "duplicate_guids": len(duplicates), "missing_meta": len(missing_meta), "empty_files": len(empty)}
