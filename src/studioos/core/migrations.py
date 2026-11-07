"""Versioned SQL migrations (database/migrations/NNN_name.sql), applied atomically."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from .config import PROJECT_ROOT
from .database import utcnow_iso
from .exceptions import StudioOSError

MIGRATIONS_DIR = PROJECT_ROOT / "database" / "migrations"
_NAME = re.compile(r"^(\d{3})_[a-z0-9_]+$")


def discover(directory: Path = MIGRATIONS_DIR) -> list[Path]:
    files = sorted(directory.glob("*.sql"))
    for f in files:
        if not _NAME.match(f.stem):
            raise StudioOSError(f"bad migration filename: {f.name}")
    return files


def latest_version(directory: Path = MIGRATIONS_DIR) -> int:
    files = discover(directory)
    return int(files[-1].stem[:3]) if files else 0


def applied_versions(conn: sqlite3.Connection) -> list[str]:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations "
                 "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
    return [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]


def current_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def pending(conn: sqlite3.Connection, directory: Path = MIGRATIONS_DIR) -> list[Path]:
    done = set(applied_versions(conn))
    return [f for f in discover(directory) if f.stem not in done]


FK_OFF_MARKER = "-- migration: foreign_keys=off"


def migrate(conn: sqlite3.Connection, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply pending migrations in order; each is all-or-nothing. Returns applied versions.

    A migration whose first line is `-- migration: foreign_keys=off` runs with foreign keys disabled (needed to
    rebuild tables SQLite cannot ALTER). It is committed only if `PRAGMA foreign_key_check` finds no violations.
    """
    applied = []
    for f in pending(conn, directory):
        sql = f.read_text(encoding="utf-8")
        fk_off = sql.lstrip().startswith(FK_OFF_MARKER)
        record = (f"INSERT INTO schema_migrations (version, applied_at) "
                  f"VALUES ('{f.stem}', '{utcnow_iso()}');\n")
        script = f"BEGIN IMMEDIATE;\n{sql}\n{record}" + ("" if fk_off else "COMMIT;")
        try:
            if fk_off:
                conn.execute("PRAGMA foreign_keys=OFF")
            conn.executescript(script)
            if fk_off:
                bad = conn.execute("PRAGMA foreign_key_check").fetchall()
                if bad:
                    raise StudioOSError(f"{len(bad)} foreign key violation(s) after rebuild")
                conn.execute("COMMIT")
        except Exception as e:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise StudioOSError(f"migration {f.name} failed: {e}") from e
        finally:
            if fk_off:
                conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(f"PRAGMA user_version={int(f.stem[:3])}")
        applied.append(f.stem)
    return applied
