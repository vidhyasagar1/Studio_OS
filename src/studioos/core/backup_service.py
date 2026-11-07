"""Encrypted, verified database backups and guarded restore.

A backup is two files in the backup directory:
  studioos_<UTC stamp>_<8 hex>.sobak           the database image, encrypted by an EncryptionProvider
  studioos_<UTC stamp>_<8 hex>.manifest.json   what it is: schema version, sizes, SHA-256 of the plaintext and of the ciphertext,
                                               provider, who made it, audit checkpoint. Written LAST: no manifest = incomplete.

Rules (each has a test):
 * Existing backups are never overwritten (exclusive create) and nothing is written unencrypted: if no provider is available the
   backup is refused. The snapshot is taken in memory (SQLite backup API) so no plaintext file ever touches the disk.
 * Verification decrypts, re-hashes, opens the image and runs `PRAGMA integrity_check`, and compares the schema version with the
   manifest. A wrong key, a damaged or truncated payload, a missing/edited manifest and a schema mismatch are all refused.
 * Restore needs an explicit `confirm=True`. By default it writes a NEW validated database under `<backup_dir>/restored/` and never
   touches the live database. Replacing the live database (`replace_live=True`, intended for the offline CLI) first takes an
   encrypted backup of the current database (the restore is refused if that fails), validates the restored image, then swaps it in
   atomically (`os.replace`), so an interrupted restore leaves the original intact. A restore never overwrites an existing file.
 * Retention is explicit (never automatic), never counts or removes `pre_restore` safety backups, and always keeps the newest N
   verified backups.
 * Restores are logged to `restore_log.jsonl` next to the backups (the audit log inside a replaced database cannot hold them).
 * Backup ids are matched against a strict pattern; no caller-supplied path is ever used."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
from pathlib import Path
from typing import Any, Optional

from . import migrations
from .database import _lock_for, utcnow
from .encryption import EncryptionError, EncryptionProvider, default_provider
from .exceptions import ConfigurationError, NotFoundError, StudioOSError, ValidationFailed

FORMAT = "studioos-backup/1"
MAGIC = b"STUDIOOS-BACKUP/1\n"
ID_RE = re.compile(r"studioos_\d{8}T\d{6}Z_[0-9a-f]{8}")
KINDS = ("manual", "scheduled", "pre_restore")
MIN_KEEP = 1


class BackupError(StudioOSError):
    """A backup could not be created, verified or restored (the message says why; nothing was overwritten)."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _snapshot(conn: sqlite3.Connection) -> bytes:
    """Consistent in-memory image of the whole database. A WAL-mode header is reset to rollback mode: the image is complete (the
    backup API copies the WAL content), and connect() switches WAL back on when the restored file is opened."""
    mem = sqlite3.connect(":memory:")
    try:
        with _lock_for(conn):
            conn.backup(mem)
        image = bytearray(mem.serialize())
    finally:
        mem.close()
    if len(image) >= 20 and image[18:20] == b"\x02\x02":
        image[18] = image[19] = 1
    return bytes(image)


def _inspect(image: bytes) -> dict[str, Any]:
    """Open an image in memory (never on disk) and report integrity and schema version."""
    mem = sqlite3.connect(":memory:")
    try:
        try:
            mem.deserialize(image)
            ok = mem.execute("PRAGMA integrity_check").fetchone()[0]
            fk = mem.execute("PRAGMA foreign_key_check").fetchall()
            version = migrations.current_version(mem)
            tables = mem.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
        except sqlite3.Error as e:
            raise BackupError(f"the database image cannot be opened: {type(e).__name__}") from None
    finally:
        mem.close()
    if ok != "ok":
        raise BackupError(f"the database image failed its integrity check: {ok}")
    if fk:
        raise BackupError("the database image has foreign-key violations")
    return {"schema_version": version, "tables": tables}


class BackupService:
    def __init__(self, conn: sqlite3.Connection, db_path, backup_dir, *, provider: Optional[EncryptionProvider] = None,
                 policy=None, identity=None, audit=None):
        self.conn = conn
        self.db_path = Path(db_path)
        self.backup_dir = Path(backup_dir)
        self._provider = provider
        self.policy, self.identity, self.audit = policy, identity, audit

    # ------------------------------------------------------------------ plumbing
    @property
    def provider(self) -> EncryptionProvider:
        if self._provider is None:
            self._provider = default_provider()
        return self._provider

    @property
    def restore_dir(self) -> Path:
        return self.backup_dir / "restored"

    def _authorize(self, key: str, actor):
        if self.policy is None:
            raise ConfigurationError("backup administration needs a policy engine")
        return self.policy.authorize_studio(key, actor)

    def _log(self, actor, action: str, backup_id: str = "", result: str = "success", **details) -> None:
        if self.audit is not None:
            self.audit.log(actor, action, "backup", backup_id, category="operations", result=result, details=details)

    @staticmethod
    def _check_id(backup_id: Any) -> str:
        if not isinstance(backup_id, str) or not ID_RE.fullmatch(backup_id):
            raise ValidationFailed("invalid backup id")
        return backup_id

    def _paths(self, backup_id: str) -> tuple[Path, Path]:
        b = self._check_id(backup_id)
        return self.backup_dir / f"{b}.sobak", self.backup_dir / f"{b}.manifest.json"

    @staticmethod
    def _write_new(path: Path, data: bytes) -> None:
        """Write via a part file and rename; both steps refuse to replace anything that exists."""
        part = path.with_name(path.name + ".part")
        with open(part, "xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            if path.exists():
                raise FileExistsError(str(path))
            os.rename(part, path)
        except BaseException:
            try:
                part.unlink()
            except OSError:
                pass
            raise

    # ------------------------------------------------------------------ create
    def create(self, actor, *, kind: str = "manual", note: str = "", _conn: Optional[sqlite3.Connection] = None,
               _authorized: bool = False) -> dict[str, Any]:
        who = actor if _authorized else self._authorize("backup.create", actor)
        if kind not in KINDS:
            raise ValidationFailed(f"kind must be one of {KINDS}")
        if not isinstance(note, str) or len(note) > 300:
            raise ValidationFailed("note must be text of at most 300 characters")
        try:
            return self._create(who, kind, note, _conn or self.conn)
        except Exception as e:
            self._log(who, "backup.failed", result="failure", reason=f"{type(e).__name__}: {str(e)[:200]}", kind=kind)
            raise

    def _create(self, who, kind: str, note: str, conn: sqlite3.Connection) -> dict[str, Any]:
        provider = self.provider                       # no provider -> refuse before reading anything
        ok, why = provider.available()
        if not ok:
            raise ConfigurationError(f"backups are encrypted and the provider is unavailable: {why}")
        checkpoint = None
        if self.audit is not None and self.identity is not None and conn is self.conn:
            try:                                       # the checkpoint lands inside the image: restores can be anchored to it
                checkpoint = self.audit.create_checkpoint(self.identity.issue_system("backup"), "backup")
            except ConfigurationError:
                checkpoint = None                      # an empty audit log has nothing to checkpoint
        image = _snapshot(conn)
        info = _inspect(image)
        payload = MAGIC + provider.encrypt(image)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        backup_id = None
        for _ in range(5):
            cand = f"studioos_{utcnow().strftime('%Y%m%dT%H%M%SZ')}_{secrets.token_hex(4)}"
            if not (self.backup_dir / f"{cand}.sobak").exists() and not (self.backup_dir / f"{cand}.manifest.json").exists():
                backup_id = cand
                break
        if backup_id is None:
            raise BackupError("could not allocate a unique backup name")
        payload_path, manifest_path = self._paths(backup_id)
        manifest = {
            "format": FORMAT, "backup_id": backup_id, "created_at": utcnow().isoformat(timespec="microseconds"),     # fine-grained: retention orders by it
            "created_by": getattr(who, "id", str(who)), "kind": kind, "note": note,
            "schema_version": info["schema_version"], "tables": info["tables"], "integrity": "ok",
            "plaintext_bytes": len(image), "plaintext_sha256": _sha(image),
            "payload_bytes": len(payload), "payload_sha256": _sha(payload),
            "provider": provider.name, "provider_scope": provider.scope,
            "audit_checkpoint": {"last_event_id": checkpoint["last_event_id"], "chain_hash": checkpoint["chain_hash"]}
            if checkpoint else None,
        }
        manifest["manifest_sha256"] = _sha(_canonical(manifest))
        self._write_new(payload_path, payload)
        try:
            self._write_new(manifest_path, json.dumps(manifest, indent=2).encode("utf-8"))
        except BaseException:
            try:
                payload_path.unlink()                  # an orphan payload without a manifest is never left behind by us
            except OSError:
                pass
            raise
        self._log(who, "backup.created", backup_id, kind=kind, schema_version=info["schema_version"],
                  plaintext_sha256=manifest["plaintext_sha256"], provider=provider.name)
        return manifest

    # ------------------------------------------------------------------ read / verify
    def _manifest(self, backup_id: str) -> dict[str, Any]:
        payload_path, manifest_path = self._paths(backup_id)
        if not manifest_path.is_file():
            if payload_path.is_file():
                raise BackupError(f"backup {backup_id} is incomplete: its manifest is missing")
            raise NotFoundError(f"backup {backup_id} not found")
        try:
            m = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise BackupError(f"backup {backup_id}: the manifest is unreadable or not valid JSON") from None
        need = ("format", "backup_id", "created_at", "schema_version", "plaintext_sha256", "payload_sha256", "payload_bytes",
                "provider", "manifest_sha256", "kind")
        if not isinstance(m, dict) or any(k not in m for k in need):
            raise BackupError(f"backup {backup_id}: the manifest is incomplete")
        if m["format"] != FORMAT or m["backup_id"] != backup_id:
            raise BackupError(f"backup {backup_id}: the manifest does not describe this backup")
        body = {k: v for k, v in m.items() if k != "manifest_sha256"}
        if _sha(_canonical(body)) != m["manifest_sha256"]:
            raise BackupError(f"backup {backup_id}: the manifest was altered or damaged")
        return m

    def _load(self, backup_id: str) -> tuple[dict[str, Any], bytes]:
        """Full verification; returns the manifest and the decrypted database image."""
        m = self._manifest(backup_id)
        payload_path, _ = self._paths(backup_id)
        if not payload_path.is_file():
            raise BackupError(f"backup {backup_id}: the encrypted payload file is missing")
        payload = payload_path.read_bytes()
        if len(payload) != m["payload_bytes"]:
            raise BackupError(f"backup {backup_id} is truncated or incomplete ({len(payload)} of {m['payload_bytes']} bytes)")
        if _sha(payload) != m["payload_sha256"]:
            raise BackupError(f"backup {backup_id} is corrupted: the payload hash differs from the manifest")
        if not payload.startswith(MAGIC):
            raise BackupError(f"backup {backup_id}: not a StudioOS backup payload")
        provider = self.provider
        if provider.name != m["provider"]:
            raise BackupError(f"backup {backup_id} was encrypted with '{m['provider']}', not '{provider.name}'")
        try:
            image = provider.decrypt(payload[len(MAGIC):])
        except EncryptionError as e:
            raise BackupError(f"backup {backup_id} cannot be decrypted with this key: {e}") from None
        if _sha(image) != m["plaintext_sha256"]:
            raise BackupError(f"backup {backup_id}: the decrypted image does not match the manifest hash")
        info = _inspect(image)
        if info["schema_version"] != m["schema_version"]:
            raise BackupError(f"backup {backup_id}: the image is at schema {info['schema_version']} but the manifest says "
                              f"{m['schema_version']}")
        return m, image

    def verify(self, backup_id: str, actor) -> dict[str, Any]:
        """Deep, read-only verification. Raises BackupError on any problem."""
        who = self._authorize("backup.verify", actor)
        try:
            m, image = self._load(backup_id)
        except BackupError as e:
            self._log(who, "backup.verification_failed", backup_id, result="failure", reason=str(e)[:300])
            raise
        latest = migrations.latest_version()
        out = {"backup_id": backup_id, "ok": True, "schema_version": m["schema_version"], "created_at": m["created_at"],
               "plaintext_bytes": len(image), "restorable": m["schema_version"] <= latest,
               "needs_migration": m["schema_version"] < latest}
        self._log(who, "backup.verified", backup_id, schema_version=m["schema_version"])
        return out

    def list(self, actor) -> list[dict[str, Any]]:
        """Metadata only (no decryption): complete backups newest first, plus orphan payloads flagged as incomplete."""
        self._authorize("backup.list", actor)
        return self._listing()

    def _listing(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.backup_dir.is_dir():
            return out
        seen = set()
        for mp in sorted(self.backup_dir.glob("studioos_*.manifest.json")):
            bid = mp.name[: -len(".manifest.json")]
            seen.add(bid)
            try:
                m = self._manifest(bid)
                payload_path, _ = self._paths(bid)
                complete = payload_path.is_file() and payload_path.stat().st_size == m["payload_bytes"]
                out.append({"backup_id": bid, "created_at": m["created_at"], "kind": m["kind"], "schema_version": m["schema_version"],
                            "bytes": m["payload_bytes"], "provider": m["provider"], "created_by": m.get("created_by", ""),
                            "status": "complete" if complete else "incomplete: payload missing or truncated"})
            except (BackupError, ValidationFailed) as e:
                out.append({"backup_id": bid, "status": f"invalid: {e}"})
        for pp in sorted(self.backup_dir.glob("studioos_*.sobak")):
            if pp.stem not in seen:
                out.append({"backup_id": pp.stem, "status": "incomplete: manifest missing"})
        return sorted(out, key=lambda r: r.get("created_at", ""), reverse=True)

    # ------------------------------------------------------------------ restore
    def restore(self, backup_id: str, actor, *, confirm: bool = False, replace_live: bool = False) -> dict[str, Any]:
        """Restore to a NEW validated file (default), or with `replace_live=True` replace the live database. Replacing releases the
        service's own connection (offline use: the CLI); every other process must be stopped. Whatever happens, the original file is
        either untouched or atomically replaced by a fully validated image."""
        who = self._authorize("backup.restore", actor)
        if confirm is not True:
            raise ValidationFailed("restoring needs explicit confirmation (confirm=True)")
        try:
            m, image = self._load(backup_id)
            latest = migrations.latest_version()
            if m["schema_version"] > latest:
                raise BackupError(f"backup {backup_id} is at schema {m['schema_version']}, newer than this program ({latest}): "
                                  "refusing to restore it")
            stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
            if not replace_live:
                self.restore_dir.mkdir(parents=True, exist_ok=True)
                target = self.restore_dir / f"restored_{backup_id}_{stamp}_{secrets.token_hex(3)}.db"
                self._write_validated(target, image, m)
                result = {"restored_to": str(target), "replaced_live": False, "needs_migration": m["schema_version"] < latest,
                          "schema_version": m["schema_version"], "pre_restore_backup": None}
            else:
                result = self._replace_live(who, backup_id, m, image, stamp, latest)
        except Exception as e:
            try:
                self._log(who, "backup.restore_failed", backup_id, result="failure", reason=f"{type(e).__name__}: {str(e)[:200]}")
            except Exception:
                pass                                   # the connection may already be closed by a live replacement attempt
            self._restore_log(who, backup_id, "failed", str(e)[:200])
            raise
        self._restore_log(who, backup_id, "replaced_live" if replace_live else "restored_copy", result["restored_to"])
        try:
            self._log(who, "backup.restored", backup_id, replaced_live=replace_live, target=result["restored_to"])
        except Exception:
            pass                                       # the audit table may belong to the database that was just replaced
        return result

    def _write_validated(self, target: Path, image: bytes, m: dict) -> None:
        """Write the image to `target` (exclusive create), then prove it opens, passes integrity and has the manifest schema."""
        try:
            with open(target, "xb") as f:
                f.write(image)
                f.flush()
                os.fsync(f.fileno())
            c = sqlite3.connect(f"file:{target.as_posix()}?mode=ro", uri=True)
            try:
                ok = c.execute("PRAGMA integrity_check").fetchone()[0]
                version = migrations.current_version(c)
            finally:
                c.close()
            if ok != "ok" or version != m["schema_version"]:
                raise BackupError("the restored file failed validation")
        except BaseException:
            try:
                target.unlink()
            except OSError:
                pass
            raise

    def _replace_live(self, who, backup_id: str, m: dict, image: bytes, stamp: str, latest: int) -> dict[str, Any]:
        live = self.db_path
        if not live.is_file():
            raise BackupError("there is no live database file to replace; restore to a new file instead")
        safety = self.create(who, kind="pre_restore", note=f"before restoring {backup_id}", _authorized=True)   # abort if this fails
        tmp = live.with_name(f"{live.name}.restore-{stamp}.tmp")
        self._write_validated(tmp, image, m)
        try:
            try:
                self.conn.close()                      # release the file (offline restore); the caller must not reuse it
            except sqlite3.Error:
                pass
            for suffix in ("-wal", "-shm"):
                leftover = live.with_name(live.name + suffix)
                if leftover.exists():
                    if leftover.stat().st_size > 0:
                        raise BackupError("the live database still has write-ahead data; close every process using it first")
                    leftover.unlink()
            os.replace(tmp, live)                      # atomic on the same volume; fails (original intact) if the file is locked
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        return {"restored_to": str(live), "replaced_live": True, "needs_migration": m["schema_version"] < latest,
                "schema_version": m["schema_version"], "pre_restore_backup": safety["backup_id"]}

    def _restore_log(self, who, backup_id: str, outcome: str, detail: str) -> None:
        try:
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            line = json.dumps({"at": utcnow().isoformat(timespec="seconds"), "by": getattr(who, "id", str(who)),
                               "backup_id": backup_id, "outcome": outcome, "detail": detail})
            with open(self.backup_dir / "restore_log.jsonl", "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    # ------------------------------------------------------------------ retention
    def apply_retention(self, actor, keep: int = 10) -> dict[str, Any]:
        """Remove the OLDEST complete, verified backups beyond `keep`. `pre_restore` safety backups are never touched. Only files
        this service wrote (matching manifest + payload names) are removed; anything else in the folder is left alone."""
        who = self._authorize("backup.retention", actor)
        if isinstance(keep, bool) or not isinstance(keep, int) or keep < MIN_KEEP or keep > 1000:
            raise ValidationFailed(f"keep must be a whole number between {MIN_KEEP} and 1000")
        eligible = []
        for row in self._listing():
            if row.get("kind") == "pre_restore" or not row.get("status") == "complete":
                continue
            try:
                self._load(row["backup_id"])           # only verified backups count toward what we keep
            except BackupError:
                continue
            eligible.append(row)
        eligible.sort(key=lambda r: r["created_at"], reverse=True)
        removed = []
        for row in eligible[keep:]:
            payload_path, manifest_path = self._paths(row["backup_id"])
            manifest_path.unlink()                     # manifest first: a half-deleted backup reads as "incomplete", never as valid
            payload_path.unlink()
            removed.append(row["backup_id"])
            self._log(who, "backup.pruned", row["backup_id"], keep=keep)
        return {"kept": [r["backup_id"] for r in eligible[:keep]], "removed": removed}
