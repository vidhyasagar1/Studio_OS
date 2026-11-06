"""Health checks. Read-only; never modifies state."""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .config import PROJECT_ROOT, Settings
from .migrations import latest_version, current_version


@dataclass
class HealthCheck:
    name: str
    ok: bool
    detail: str = ""


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_probe"
        probe.write_text("x")
        probe.unlink()
        return True
    except OSError:
        return False


def run_health_checks(settings: Settings, conn: Optional[sqlite3.Connection] = None) -> list[HealthCheck]:
    checks: list[HealthCheck] = []
    checks.append(HealthCheck("python>=3.11", sys.version_info >= (3, 11), sys.version.split()[0]))
    for mod in ("pydantic", "yaml", "streamlit", "pytest"):
        found = importlib.util.find_spec(mod) is not None
        checks.append(HealthCheck(f"module:{mod}", found, "installed" if found else "missing"))
    for label, p in (("data_dir", settings.db_path.parent), ("log_dir", settings.log_dir),
                     ("backup_dir", settings.backup_dir)):
        checks.append(HealthCheck(f"writable:{label}", _writable(p), str(p)))
    defs = list(settings.agents_dir.glob("*/profile.yaml")) if settings.agents_dir.is_dir() else []
    checks.append(HealthCheck("agent_definitions", len(defs) > 0, f"{len(defs)} definition file(s)"))
    if conn is not None:
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            checks.append(HealthCheck("db:integrity", integrity == "ok", integrity))
            fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
            checks.append(HealthCheck("db:foreign_keys", fk == 1, f"foreign_keys={fk}"))
            cur, latest = current_version(conn), latest_version()
            checks.append(HealthCheck("db:schema_current", cur == latest, f"version {cur} / latest {latest}"))
            if cur >= 13:
                from ..governance.audit_manager import AuditManager
                chain = AuditManager(conn).verify_chain()
                checks.append(HealthCheck("audit:chain", chain["ok"], (
                    f"{chain['hashed']} hashed rows, {chain['legacy_unchained']} legacy, "
                    f"{chain.get('checkpoints', {}).get('count', 0)} checkpoints, head {chain['head'][:12] or 'none'}"
                    if chain["ok"] else f"BROKEN at row {chain['first_break']}: {chain['reason']}")))
            bad = conn.execute("PRAGMA foreign_key_check").fetchall()
            checks.append(HealthCheck("db:fk_consistency", not bad, f"{len(bad)} violation(s)"))
        except sqlite3.Error as e:
            checks.append(HealthCheck("db:accessible", False, str(e)))
    broad = []
    for label, roots in (("unity", settings.unity_roots), ("import", settings.import_roots),
                         ("evidence", settings.evidence_roots)):
        for r in roots:
            try:
                rp = Path(r).resolve()
            except OSError:
                continue
            root = PROJECT_ROOT.resolve()
            # a drive root, the user's home, the repo itself, or any parent of the repo is "everything"
            if rp == Path(rp.anchor) or rp == Path.home().resolve() or rp == root or rp in root.parents:
                broad.append(f"{label}:{rp}")
    checks.append(HealthCheck("fs_roots_narrow", not broad,
                              "allowed folders are specific" if not broad
                              else f"too broad (defeats the path policy): {', '.join(broad)}"))
    checks.append(HealthCheck("external_api_disabled", not settings.external_api_enabled,
                              "external AI API is disabled" if not settings.external_api_enabled
                              else "WARNING: external API enabled"))
    return checks


def all_ok(checks: list[HealthCheck]) -> bool:
    return all(c.ok for c in checks)
