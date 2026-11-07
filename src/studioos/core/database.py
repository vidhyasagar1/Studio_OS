"""SQLite connection management, transactions, UTC time and backups.

Connections run in autocommit mode (isolation_level=None); all writes go through
`transaction()`, which nests via SAVEPOINTs and serializes writers per connection.
"""
from __future__ import annotations

import itertools
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Union

from .exceptions import StudioOSError

_fallback_lock = threading.RLock()
_counter = itertools.count()


class _Result:
    """A fully fetched query result. Reading it later never touches the shared connection, so one thread cannot disturb a statement
    another thread is stepping (the cause of `InterfaceError: bad parameter or other API misuse` found by the WP12 thread test)."""
    __slots__ = ("_rows", "_pos", "lastrowid", "rowcount", "description", "arraysize")

    def __init__(self, rows, lastrowid, rowcount, description):
        self._rows, self._pos = rows, 0
        self.lastrowid, self.rowcount, self.description, self.arraysize = lastrowid, rowcount, description, 1

    def fetchone(self):
        if self._pos >= len(self._rows):
            return None
        self._pos += 1
        return self._rows[self._pos - 1]

    def fetchall(self):
        rest, self._pos = self._rows[self._pos:], len(self._rows)
        return rest

    def fetchmany(self, size=None):
        n = self.arraysize if size is None else size
        chunk = self._rows[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk

    def __iter__(self):
        return iter(self.fetchall())

    def close(self) -> None:
        self._rows = []


class StudioConnection(sqlite3.Connection):
    """sqlite3 connection that carries its own re-entrant lock. One connection is shared by every thread of the process (the dashboard
    runs sessions in threads over one orchestrator), and sqlite3 statements are not safe to step concurrently, so EVERY call runs under
    this lock and `execute` returns a fully fetched result. A thread inside `transaction()` holds the lock for the whole block, so other
    threads wait instead of seeing half-finished work."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.studio_lock = threading.RLock()

    def execute(self, sql, *args):
        with self.studio_lock:
            cur = super().execute(sql, *args)
            rows = cur.fetchall() if cur.description is not None else []
            return _Result(rows, cur.lastrowid, cur.rowcount, cur.description)

    def executemany(self, sql, *args):
        with self.studio_lock:
            return super().executemany(sql, *args)

    def executescript(self, script):
        with self.studio_lock:
            return super().executescript(script)

    def commit(self):
        with self.studio_lock:
            return super().commit()

    def rollback(self):
        with self.studio_lock:
            return super().rollback()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def utcnow_iso() -> str:
    return utcnow().isoformat(timespec="seconds")


def _lock_for(conn: sqlite3.Connection) -> threading.RLock:
    return getattr(conn, "studio_lock", _fallback_lock)


def connect(path: Union[str, Path]) -> sqlite3.Connection:
    is_memory = str(path) == ":memory:"
    if not is_memory:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None,
                           factory=StudioConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    if not is_memory:
        conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Atomic block. Nested use creates a SAVEPOINT; errors roll back that scope only."""
    with _lock_for(conn):
        if conn.in_transaction:
            name = f"sp_{next(_counter)}"
            conn.execute(f"SAVEPOINT {name}")
            try:
                yield conn
            except BaseException:
                conn.execute(f"ROLLBACK TO {name}")
                conn.execute(f"RELEASE {name}")
                raise
            else:
                conn.execute(f"RELEASE {name}")
        else:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")


@contextmanager
def open_db(path: Union[str, Path]) -> Iterator[sqlite3.Connection]:
    """Safe connection handling: always closed."""
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()


def init_db(path: Union[str, Path]) -> sqlite3.Connection:
    from .migrations import migrate
    conn = connect(path)
    migrate(conn)
    return conn


def backup_database(conn: sqlite3.Connection, dest_dir: Union[str, Path], keep: int = 10) -> Path:
    """Consistent online backup via the SQLite backup API; verified, old backups pruned."""
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
    dest = dest_dir / f"studioos_{stamp}.db"
    n = 1
    while dest.exists():
        dest = dest_dir / f"studioos_{stamp}_{n}.db"
        n += 1
    target = sqlite3.connect(str(dest))
    try:
        with _lock_for(conn):
            conn.backup(target)
        ok = target.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        target.close()
    if ok != "ok":
        raise StudioOSError(f"backup failed integrity check: {ok}")
    for old in sorted(dest_dir.glob("studioos_*.db"))[:-keep]:
        old.unlink()  # prune only our own timestamped backups
    return dest


def like_pattern(text: str) -> str:
    """Escape LIKE wildcards so user text matches literally. Use with: LIKE ? ESCAPE '!'"""
    esc = text.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{esc}%"
