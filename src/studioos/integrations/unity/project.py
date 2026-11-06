"""Read-only Unity project inspection. Never writes to, builds, or launches a Unity project."""
from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ...core.exceptions import ValidationFailed

MAX_ENTRIES = 200_000
TARGET_SERIES = "2022.3"
_VERSION_RE = re.compile(r"^m_EditorVersion:\s*(\S+)", re.M)

ASSET_CATEGORIES = {
    ".png": "texture", ".jpg": "texture", ".jpeg": "texture", ".tga": "texture", ".psd": "texture",
    ".fbx": "model", ".obj": "model", ".blend": "model",
    ".wav": "audio", ".mp3": "audio", ".ogg": "audio",
    ".mat": "material", ".shader": "shader", ".shadergraph": "shader",
    ".prefab": "prefab", ".unity": "scene", ".anim": "animation", ".controller": "animation",
    ".cs": "script", ".asmdef": "script", ".asset": "asset", ".ttf": "font", ".otf": "font",
}


@dataclass
class UnityProjectInfo:
    path: str
    editor_version: str
    has_packages_manifest: bool


@dataclass
class ValidationIssue:
    severity: str          # error | warning | info
    message: str


@dataclass
class ValidationReport:
    path: str
    valid: bool
    issues: list[ValidationIssue] = field(default_factory=list)


def _resolve_dir(path: str | Path) -> Path:
    p = Path(path).expanduser()
    try:
        p = p.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValidationFailed(f"path does not exist: {path}") from None
    if not p.is_dir():
        raise ValidationFailed(f"not a directory: {path}")
    return p


def is_link(p: Path) -> bool:
    """True for symlinks AND NTFS junctions (os.walk/Path.is_symlink do not treat junctions as links)."""
    isjunction = getattr(os.path, "isjunction", None)
    return p.is_symlink() or bool(isjunction and isjunction(p))


def _walk(root: Path):
    """Bounded walk that never follows symlinks or junctions."""
    count = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if not is_link(Path(dirpath) / d)]
        for name in filenames:
            count += 1
            if count > MAX_ENTRIES:
                raise ValidationFailed(f"project too large to inspect (> {MAX_ENTRIES} files)")
            fp = Path(dirpath) / name
            if not is_link(fp):
                yield fp


def detect_unity_project(path: str | Path) -> Optional[UnityProjectInfo]:
    root = _resolve_dir(path)
    version_file = root / "ProjectSettings" / "ProjectVersion.txt"
    if not (root / "Assets").is_dir() or not version_file.is_file():
        return None
    m = _VERSION_RE.search(version_file.read_text(encoding="utf-8", errors="replace")[:4000])
    return UnityProjectInfo(str(root), m.group(1) if m else "unknown",
                            (root / "Packages" / "manifest.json").is_file())


def validate_project(path: str | Path, target_series: str = TARGET_SERIES) -> ValidationReport:
    root = _resolve_dir(path)
    info = detect_unity_project(root)
    if info is None:
        return ValidationReport(str(root), False, [ValidationIssue("error", "not a Unity project "
                                "(needs Assets/ and ProjectSettings/ProjectVersion.txt)")])
    issues: list[ValidationIssue] = []
    if not info.editor_version.startswith(target_series):
        issues.append(ValidationIssue("error", f"editor version {info.editor_version} is not in the "
                                               f"{target_series}.x LTS series"))
    if not info.has_packages_manifest:
        issues.append(ValidationIssue("warning", "Packages/manifest.json is missing"))
    if not (root / "Assets" / "Scripts").is_dir():
        issues.append(ValidationIssue("warning", "Assets/Scripts folder not found (convention)"))
    if not (root / "ProjectSettings" / "EditorBuildSettings.asset").is_file():
        issues.append(ValidationIssue("warning", "EditorBuildSettings.asset missing: no build scene list"))
    if not any(f.suffix == ".asmdef" for f in _walk(root / "Assets")):
        issues.append(ValidationIssue("info", "no assembly definitions (.asmdef) found"))
    return ValidationReport(str(root), not any(i.severity == "error" for i in issues), issues)


def inspect_source_structure(path: str | Path) -> dict:
    """C# organization: counts by folder, asmdefs, test/editor scripts, scripts outside Assets/Scripts."""
    root = _resolve_dir(path)
    assets = root / "Assets"
    if not assets.is_dir():
        raise ValidationFailed("no Assets folder")
    by_folder: Counter = Counter()
    asmdefs, outside, editor, tests = [], [], 0, 0
    total = 0
    for f in _walk(assets):
        rel = f.relative_to(assets)
        if f.suffix == ".asmdef":
            asmdefs.append(rel.as_posix())
        if f.suffix != ".cs":
            continue
        total += 1
        parts = rel.parts
        by_folder[parts[0] if len(parts) > 1 else "(Assets root)"] += 1
        if "Editor" in parts[:-1]:
            editor += 1
        if "Tests" in parts[:-1] or f.stem.endswith("Tests"):
            tests += 1
        if parts[0] != "Scripts" and "Tests" not in parts and "Editor" not in parts[:-1]:
            outside.append(rel.as_posix())
    return {"cs_files": total, "by_top_folder": dict(by_folder), "asmdefs": sorted(asmdefs),
            "editor_scripts": editor, "test_scripts": tests,
            "scripts_outside_Scripts_folder": sorted(outside)[:200]}


def scene_manifest(path: str | Path) -> list[dict]:
    root = _resolve_dir(path)
    in_build = {s["path"] for s in build_configuration(root)["scenes"]}
    out = []
    for f in sorted(_walk(root / "Assets")):
        if f.suffix == ".unity":
            rel = f.relative_to(root).as_posix()
            out.append({"path": rel, "bytes": f.stat().st_size, "in_build_settings": rel in in_build})
    return out


def asset_manifest(path: str | Path) -> dict:
    root = _resolve_dir(path)
    by_cat: Counter = Counter()
    by_ext: Counter = Counter()
    missing_meta: list[str] = []
    total = 0
    for f in _walk(root / "Assets"):
        if f.suffix == ".meta":
            continue
        total += 1
        by_ext[f.suffix.lower() or "(none)"] += 1
        by_cat[ASSET_CATEGORIES.get(f.suffix.lower(), "other")] += 1
        if not f.with_name(f.name + ".meta").exists():
            missing_meta.append(f.relative_to(root).as_posix())
    return {"total_assets": total, "by_category": dict(by_cat), "by_extension": dict(by_ext),
            "missing_meta_files": sorted(missing_meta)[:200]}


def _setting(text: str, key: str) -> Optional[str]:
    m = re.search(rf"^\s*{re.escape(key)}:\s*(.*)$", text, re.M)
    return m.group(1).strip() if m else None


def build_configuration(path: str | Path) -> dict:
    root = _resolve_dir(path)
    scenes: list[dict] = []
    ebs = root / "ProjectSettings" / "EditorBuildSettings.asset"
    if ebs.is_file():
        enabled, current = None, None
        for line in ebs.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip().lstrip("- ").strip()
            if s.startswith("enabled:"):
                enabled = s.split(":", 1)[1].strip() == "1"
            elif s.startswith("path:"):
                current = s.split(":", 1)[1].strip()
                scenes.append({"path": current, "enabled": True if enabled is None else enabled})
                enabled = None
    cfg: dict = {"scenes": scenes, "product_name": None, "company_name": None, "bundle_version": None}
    ps = root / "ProjectSettings" / "ProjectSettings.asset"
    if ps.is_file():
        text = ps.read_text(encoding="utf-8", errors="replace")[:2_000_000]
        cfg.update(product_name=_setting(text, "productName"), company_name=_setting(text, "companyName"),
                   bundle_version=_setting(text, "bundleVersion"))
    return cfg
