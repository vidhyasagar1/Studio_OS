# Backup and restore

Status: **Implemented and tested** (real Windows DPAPI on this machine; 31 tests in `tests/security/test_wp6_backup.py` plus the policy
negative tests). Limits are listed at the end - read them before relying on backups.

## What a backup is
Two files in the backup folder (`STUDIOOS_BACKUP_DIR`, default `data/backups`):

| File | Content |
|---|---|
| `studioos_<UTC stamp>_<8 hex>.sobak` | the whole database image, **encrypted** (Windows DPAPI, current-user scope, with an application-specific entropy value) |
| `studioos_<UTC stamp>_<8 hex>.manifest.json` | format, id, time, creator, kind, schema version, table count, plaintext size + SHA-256, payload size + SHA-256, provider, audit checkpoint (event id + chain hash), manifest SHA-256 |

The manifest is written last, so a payload without a manifest is an *incomplete* backup and is listed as such. The snapshot is taken
in memory with the SQLite backup API: **no plaintext file ever touches the disk**. An audit checkpoint is created first, so the image
carries a signed anchor of the audit chain. The legacy plaintext `backup_database()` helper still exists for tests but no command,
dashboard button or script uses it any more.

## Encryption and keys
* Only an OS-provided, maintained facility is used: **Windows DPAPI** through `ctypes` (`core/encryption.py`). No cipher is written
  by hand and no crypto package was installed (installs are forbidden here). If no provider is available the backup is **refused**,
  never written unencrypted.
* There is **no key file, passphrase or secret** in the repository, in `.env`, in logs or in the manifest, so none can be committed.
  The key lives in the Windows user profile.
* `EncryptionProvider` is the extension point. An AES-GCM provider (`cryptography`) with a passphrase-derived or externally held key
  can be added once that dependency is approved; it is deliberately not simulated with `hashlib`/`hmac`.

## Commands (need an operator sign-in; `STUDIOOS_OPERATOR` + prompt)
| Command | Who | What |
|---|---|---|
| `backup` | operator, approver, owner (or `system:backup`) | create, verify the image (open + integrity + foreign keys), write encrypted backup + manifest |
| `backup-list` | operator and above | metadata only, newest first; flags incomplete/invalid entries |
| `backup-verify <id>` | operator and above | decrypt, re-hash, open, `integrity_check`, compare schema with the manifest |
| `restore <id> --yes` | **owner only** | write a NEW validated database under `<backup dir>/restored/`; the live database is not touched |
| `restore <id> --yes --replace-live` | **owner only** | offline replacement of the live database (see below) |
| `backup-prune --keep N` | **owner only** | remove the oldest verified backups beyond N |

Scripts: `scripts\backup.bat`, `scripts\restore.bat` (added with WP11).

## Restore rules
1. Needs `--yes` / `confirm=True`; anything else is refused before reading the backup.
2. The backup is fully verified first: payload size and SHA-256, decrypt (wrong user/key fails), plaintext SHA-256, open,
   `integrity_check`, foreign keys, schema version equals the manifest.
3. A backup from a **newer** schema than the program is refused. An older one is restorable and reported `needs_migration` (the
   next start applies the migrations).
4. Default restore writes `restored_<id>_<stamp>_<random>.db` (exclusive create - nothing is ever overwritten), then re-opens it
   read-only and validates it; a file that fails validation is deleted.
5. `--replace-live`: first an encrypted `pre_restore` backup of the **current** database is made - if that fails, nothing is
   replaced. The image is written to `<live>.restore-<stamp>.tmp`, validated, then swapped in with an atomic `os.replace` after the
   service closes its own connection. If the swap fails (for example another process holds the file) the original stays in place and
   the temp file is removed; an interrupted restore therefore never leaves a half-written database. **Stop the dashboard and every
   other StudioOS process first.**
6. Every attempt is written to `restore_log.jsonl` in the backup folder (the audit log inside a replaced database cannot hold it),
   and to the audit log where it still exists (`backup.restored`, `backup.restore_failed`).
7. After restoring, events written after the backup was taken are not in the database. Run the audit verification (Security and
   Access -> Audit integrity); the restored chain verifies up to the backup's checkpoint.

To use a restored copy without replacing anything: stop the app, set `STUDIOOS_DB_PATH` to the file under `restored/`, start it.

## Retention
Explicit only (no background job). `backup-prune --keep N` (1..1000, default 10) keeps the newest N **verified** backups, never counts
or removes `pre_restore` safety backups, never removes a backup that fails verification (so damaged files stay visible for a human),
ignores files it did not write, and deletes the manifest before the payload so a half-deleted backup reads as incomplete.

## What the tests prove
Round trip and ciphertext without plaintext; wrong key and tampered blob refused; refusal when no provider exists (nothing written);
manifest, hashes and consistency with the live database; existing files never overwritten; corrupted, truncated, missing payload;
missing, edited, malformed and swapped manifests; schema newer than the program and manifest/image schema mismatch; confirmation
required; default restore leaves the live database alone; live replacement with pre-restore backup and atomic swap; interrupted swap
leaves the live database intact and no temp file; failed safety backup aborts the replacement; invalid restored copy removed; strict
backup-id validation (no traversal); every action denied for agents, viewers, name strings, missing principals and (for restore and
retention) operators and approvers; retention rules; CLI flow including wrong passphrase and missing `--yes`.

## Limits (honest list)
* **DPAPI is bound to the Windows user profile.** A backup cannot be decrypted by another user, on another machine, or after the
  profile is lost/reset; there is no key export. Keep a second copy of the *business-critical* data through a process you control,
  or approve a library-based provider with an externally held key. This is the main operational risk of the current design.
* The audit anchor key (`data/audit_anchor.key`) is a separate file outside the database and is **not** inside the backup. Without
  it, checkpoint HMACs from before the restore can no longer be verified; copy that file to a safe place once.
* The manifest is a checksummed description, not a signature: someone who can rewrite the folder can replace both files with a
  consistent but different pair. The payload is authenticated by DPAPI, so only a holder of the key can produce a restorable one.
* Backups are only as fresh as the last run; there is no scheduler job for them.
* Restoring while another process uses the live database is refused by Windows file locking rather than coordinated.
