"""WP6: encrypted backup and restore - real Windows DPAPI where available; wrong key, damage, truncation, schema mismatch,
interrupted restore, authorization, retention. Passphrases are throwaway test values on temporary databases."""
import json
import os
import sqlite3
import sys

import pytest

from studioos.core import backup_service, migrations
from studioos.core.backup_service import BackupError, BackupService
from studioos.core.config import Settings
from studioos.core.database import init_db
from studioos.core.encryption import DpapiProvider, EncryptionError, EncryptionProvider
from studioos.core.exceptions import AuthenticationError, ConfigurationError, NotFoundError, PermissionDenied, ValidationFailed
from studioos.studio.orchestrator import StudioOrchestrator
from tests.conftest import AGENTS_DIR, make_people

DENIED = (PermissionDenied, AuthenticationError)
needs_dpapi = pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI is only available on Windows")


@pytest.fixture
def env(tmp_path):
    """A real file database with the full orchestrator, real DPAPI and a backup folder."""
    settings = Settings(db_path=tmp_path / "live.db", agents_dir=AGENTS_DIR, reports_dir=tmp_path / "r",
                        backup_dir=tmp_path / "bk", log_dir=tmp_path / "logs")
    conn = init_db(settings.db_path)
    o = StudioOrchestrator(conn, settings)
    o.bootstrap()
    o.people = make_people(o.identity)
    o.tasks.create_project("Backed up game")
    yield o
    try:
        conn.close()
    except sqlite3.Error:
        pass


def projects(path):
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return [r[0] for r in c.execute("SELECT name FROM projects ORDER BY id")]
    finally:
        c.close()


def files(o):
    return sorted(p.name for p in o.settings.backup_dir.iterdir()) if o.settings.backup_dir.is_dir() else []


# ------------------------------------------------------------------ encryption
@needs_dpapi
def test_dpapi_round_trips_and_the_ciphertext_does_not_contain_the_plaintext():
    p = DpapiProvider()
    data = b"SQLite format 3\x00" + b"secret studio roadmap " * 5000
    blob = p.encrypt(data)
    assert blob != data and b"secret studio roadmap" not in blob and p.decrypt(blob) == data


@needs_dpapi
def test_a_different_key_or_a_damaged_blob_cannot_decrypt():
    blob = DpapiProvider().encrypt(b"x" * 4096)
    with pytest.raises(EncryptionError):
        DpapiProvider(entropy=b"another application key").decrypt(blob)
    bad = bytearray(blob)
    bad[len(bad) // 2] ^= 0x01
    with pytest.raises(EncryptionError):
        DpapiProvider().decrypt(bytes(bad))
    for empty in (b"", None):
        with pytest.raises(EncryptionError):
            DpapiProvider().decrypt(empty)


def test_no_cipher_is_implemented_in_the_project():
    src = (backup_service.__file__, sys.modules["studioos.core.encryption"].__file__)
    for f in src:
        text = open(f, encoding="utf-8").read().lower()
        assert "xor" not in text.replace("xor-ed", "") and "from hashlib import" not in text and "import pyaes" not in text


def test_without_a_provider_the_backup_is_refused_and_nothing_is_written(env):
    class Missing(EncryptionProvider):
        name = "missing"

        def available(self):
            return False, "no key store"

        def encrypt(self, data):
            raise AssertionError("must not be called")

        decrypt = encrypt
    svc = BackupService(env.conn, env.settings.db_path, env.settings.backup_dir, provider=Missing(), policy=env.policy,
                        identity=env.identity, audit=env.audit)
    with pytest.raises(ConfigurationError, match="unavailable"):
        svc.create(env.people.owner)
    assert files(env) == []


# ------------------------------------------------------------------ create and verify
@needs_dpapi
def test_a_backup_has_a_manifest_hashes_and_verifies(env):
    m = env.backups.create(env.people.operator, note="before the demo")
    assert m["schema_version"] == migrations.latest_version() and m["integrity"] == "ok" and m["provider"] == "windows-dpapi"
    assert m["kind"] == "manual" and m["created_by"] == "Oscar Operator" and m["audit_checkpoint"]["last_event_id"] > 0
    assert files(env) == [f"{m['backup_id']}.manifest.json", f"{m['backup_id']}.sobak"]
    payload = (env.settings.backup_dir / f"{m['backup_id']}.sobak").read_bytes()
    assert b"SQLite format 3" not in payload and b"Backed up game" not in payload       # encrypted at rest
    assert len(payload) == m["payload_bytes"]
    v = env.backups.verify(m["backup_id"], env.people.operator)
    assert v["ok"] and v["restorable"] and v["needs_migration"] is False
    assert [r["backup_id"] for r in env.backups.list(env.people.operator)] == [m["backup_id"]]
    assert env.audit.query(action_prefix="backup.created") and env.audit.query(action_prefix="backup.verified")
    assert env.audit.verify_integrity()["ok"]


@needs_dpapi
def test_existing_backups_are_never_overwritten(env):
    a = env.backups.create(env.people.operator)
    b = env.backups.create(env.people.operator)
    assert a["backup_id"] != b["backup_id"] and len(files(env)) == 4
    before = (env.settings.backup_dir / f"{a['backup_id']}.sobak").read_bytes()
    with pytest.raises(FileExistsError):                                                   # even a forced collision refuses
        env.backups._write_new(env.settings.backup_dir / f"{a['backup_id']}.sobak", b"x")
    assert (env.settings.backup_dir / f"{a['backup_id']}.sobak").read_bytes() == before
    assert not [f for f in files(env) if f.endswith(".part")]


@needs_dpapi
def test_the_backup_is_a_consistent_image_of_the_live_database(env):
    env.tasks.create_project("Second")
    m = env.backups.create(env.people.owner)
    env.tasks.create_project("Created after the backup")
    r = env.backups.restore(m["backup_id"], env.people.owner, confirm=True)
    assert projects(r["restored_to"]) == ["Backed up game", "Second"]                      # the later project is not in it
    assert projects(env.settings.db_path)[-1] == "Created after the backup"                # live database untouched


@needs_dpapi
def test_verify_refuses_a_corrupted_a_truncated_and_a_missing_payload(env):
    m = env.backups.create(env.people.owner)
    bid = m["backup_id"]
    payload = env.settings.backup_dir / f"{bid}.sobak"
    good = payload.read_bytes()
    bad = bytearray(good)
    bad[len(bad) // 2] ^= 0xFF
    payload.write_bytes(bytes(bad))
    with pytest.raises(BackupError, match="corrupted"):
        env.backups.verify(bid, env.people.owner)
    payload.write_bytes(good[: len(good) // 2])
    with pytest.raises(BackupError, match="truncated or incomplete"):
        env.backups.verify(bid, env.people.owner)
    payload.unlink()
    with pytest.raises(BackupError, match="payload file is missing"):
        env.backups.verify(bid, env.people.owner)
    payload.write_bytes(good)
    assert env.backups.verify(bid, env.people.owner)["ok"]                                 # and the intact file passes again
    assert env.audit.query(action_prefix="backup.verification_failed")


@needs_dpapi
def test_a_manifest_that_is_missing_edited_or_for_another_backup_is_refused(env):
    a = env.backups.create(env.people.owner)
    b = env.backups.create(env.people.owner)
    mp = env.settings.backup_dir / f"{a['backup_id']}.manifest.json"
    original = mp.read_text(encoding="utf-8")
    edited = json.loads(original)
    edited["schema_version"] = 3
    mp.write_text(json.dumps(edited), encoding="utf-8")
    with pytest.raises(BackupError, match="altered or damaged"):
        env.backups.verify(a["backup_id"], env.people.owner)
    mp.write_text("{not json", encoding="utf-8")
    with pytest.raises(BackupError, match="unreadable"):
        env.backups.verify(a["backup_id"], env.people.owner)
    mp.write_text(json.dumps({"format": "x"}), encoding="utf-8")
    with pytest.raises(BackupError, match="incomplete"):
        env.backups.verify(a["backup_id"], env.people.owner)
    (env.settings.backup_dir / f"{b['backup_id']}.manifest.json").replace(mp)               # b's manifest under a's name
    with pytest.raises(BackupError, match="does not describe this backup"):
        env.backups.verify(a["backup_id"], env.people.owner)
    mp.unlink()
    with pytest.raises(BackupError, match="manifest is missing"):
        env.backups.verify(a["backup_id"], env.people.owner)
    listing = {r["backup_id"]: r["status"] for r in env.backups.list(env.people.owner)}
    assert listing[a["backup_id"]].startswith("incomplete") and listing[b["backup_id"]].startswith("incomplete")


@needs_dpapi
def test_a_wrong_key_cannot_verify_or_restore(env):
    m = env.backups.create(env.people.owner)
    other = BackupService(env.conn, env.settings.db_path, env.settings.backup_dir, provider=DpapiProvider(entropy=b"wrong key"),
                          policy=env.policy, identity=env.identity, audit=env.audit)
    with pytest.raises(BackupError, match="cannot be decrypted with this key"):
        other.verify(m["backup_id"], env.people.owner)
    with pytest.raises(BackupError, match="cannot be decrypted"):
        other.restore(m["backup_id"], env.people.owner, confirm=True)
    assert not env.backups.restore_dir.exists() or not list(env.backups.restore_dir.iterdir())


@needs_dpapi
def test_a_schema_mismatch_between_manifest_and_image_is_refused_and_a_newer_backup_is_not_restored(env, monkeypatch):
    m = env.backups.create(env.people.owner)
    # a program that is older than the backup must refuse it
    monkeypatch.setattr(migrations, "latest_version", lambda *a, **k: m["schema_version"] - 1)
    with pytest.raises(BackupError, match="newer than this program"):
        env.backups.restore(m["backup_id"], env.people.owner, confirm=True)
    assert env.backups.verify(m["backup_id"], env.people.owner)["restorable"] is False
    monkeypatch.undo()
    # a manifest whose schema disagrees with the image (hash fixed up to be self-consistent) is refused by the cross-check
    mp = env.settings.backup_dir / f"{m['backup_id']}.manifest.json"
    d = json.loads(mp.read_text(encoding="utf-8"))
    d["schema_version"] -= 1
    del d["manifest_sha256"]
    d["manifest_sha256"] = backup_service._sha(backup_service._canonical(d))
    mp.write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(BackupError, match="schema"):
        env.backups.verify(m["backup_id"], env.people.owner)


@needs_dpapi
def test_an_older_schema_backup_is_restorable_and_reported_as_needing_migration(env, monkeypatch):
    m = env.backups.create(env.people.owner)
    monkeypatch.setattr(migrations, "latest_version", lambda *a, **k: m["schema_version"] + 1)
    v = env.backups.verify(m["backup_id"], env.people.owner)
    assert v["restorable"] and v["needs_migration"]
    r = env.backups.restore(m["backup_id"], env.people.owner, confirm=True)
    assert r["needs_migration"] is True


# ------------------------------------------------------------------ restore
@needs_dpapi
def test_restore_needs_explicit_confirmation_and_never_touches_the_live_database_by_default(env):
    m = env.backups.create(env.people.owner)
    live_before = env.settings.db_path.read_bytes()
    for confirm in (False, None, 1, "yes"):
        with pytest.raises(ValidationFailed, match="explicit confirmation"):
            env.backups.restore(m["backup_id"], env.people.owner, confirm=confirm)
    assert not env.backups.restore_dir.exists()
    r = env.backups.restore(m["backup_id"], env.people.owner, confirm=True)
    assert r["replaced_live"] is False and r["pre_restore_backup"] is None and os.path.isfile(r["restored_to"])
    assert os.path.dirname(r["restored_to"]) == str(env.backups.restore_dir)
    c = init_db(r["restored_to"])                                                           # opens, migrates cleanly, intact
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    c.close()
    again = env.backups.restore(m["backup_id"], env.people.owner, confirm=True)
    assert again["restored_to"] != r["restored_to"] and os.path.isfile(r["restored_to"])    # nothing overwritten
    log = [json.loads(x) for x in (env.settings.backup_dir / "restore_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [e["outcome"] for e in log] == ["restored_copy", "restored_copy"] and log[0]["by"] == "Vidhya"


@needs_dpapi
def test_replacing_the_live_database_backs_up_the_current_one_first_and_swaps_atomically(env):
    m = env.backups.create(env.people.owner)
    env.tasks.create_project("Newer than the backup")
    live = env.settings.db_path
    r = env.backups.restore(m["backup_id"], env.people.owner, confirm=True, replace_live=True)
    assert r["replaced_live"] and r["restored_to"] == str(live) and r["pre_restore_backup"]
    assert projects(live) == ["Backed up game"]                                             # rolled back to the backup
    assert not [p for p in live.parent.iterdir() if ".restore-" in p.name]                  # no temp file left
    # the previous state was kept as an encrypted pre_restore backup that verifies and still holds the newer project
    c2 = init_db(live)
    svc = BackupService(c2, live, env.settings.backup_dir, policy=env.policy, identity=env.identity, audit=env.audit)
    safety = r["pre_restore_backup"]
    rows = {x["backup_id"]: x for x in svc._listing()}
    assert rows[safety]["kind"] == "pre_restore"
    _, image = svc._load(safety)
    mem = sqlite3.connect(":memory:")
    mem.deserialize(image)
    assert [x[0] for x in mem.execute("SELECT name FROM projects ORDER BY id")][-1] == "Newer than the backup"
    c2.close()


@needs_dpapi
def test_an_interrupted_restore_leaves_the_live_database_untouched(env, monkeypatch):
    m = env.backups.create(env.people.owner)
    env.tasks.create_project("Must survive")
    names = projects(env.settings.db_path)

    def crash(src, dst):
        raise OSError("simulated power loss during the swap")
    monkeypatch.setattr(os, "replace", crash)
    with pytest.raises(OSError, match="power loss"):
        env.backups.restore(m["backup_id"], env.people.owner, confirm=True, replace_live=True)
    monkeypatch.undo()
    assert not [p for p in env.settings.db_path.parent.iterdir() if ".restore-" in p.name]  # temp cleaned up
    c = sqlite3.connect(env.settings.db_path)                                                # the live data is all still there; only
    assert [r[0] for r in c.execute("SELECT name FROM projects ORDER BY id")] == names       # audit rows of the attempt were added
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    c.close()
    assert [json.loads(x)["outcome"] for x in (env.settings.backup_dir / "restore_log.jsonl").read_text("utf-8").splitlines()] == ["failed"]


@needs_dpapi
def test_a_failed_safety_backup_aborts_the_replacement(env, monkeypatch):
    m = env.backups.create(env.people.owner)
    before = env.settings.db_path.read_bytes()
    real = env.backups.create

    def fail(*a, **k):
        raise BackupError("disk full while writing the safety backup")
    monkeypatch.setattr(env.backups, "create", fail)
    with pytest.raises(BackupError, match="disk full"):
        env.backups.restore(m["backup_id"], env.people.owner, confirm=True, replace_live=True)
    monkeypatch.setattr(env.backups, "create", real)
    assert env.settings.db_path.read_bytes() == before
    assert not [p for p in env.settings.db_path.parent.iterdir() if ".restore-" in p.name]


@needs_dpapi
def test_a_restored_copy_that_fails_validation_is_removed(env, monkeypatch):
    m = env.backups.create(env.people.owner)
    monkeypatch.setattr(migrations, "current_version", lambda *a, **k: 1)                   # the written file will "disagree"
    # _inspect inside _load uses the same function, so patch only the post-write check by changing the manifest expectation
    monkeypatch.undo()
    real = backup_service.migrations.current_version
    calls = {"n": 0}

    def flaky(conn):
        calls["n"] += 1
        return real(conn) if calls["n"] == 1 else real(conn) + 100                          # second look (the written file) differs
    monkeypatch.setattr(backup_service.migrations, "current_version", flaky)
    with pytest.raises(BackupError, match="failed validation"):
        env.backups.restore(m["backup_id"], env.people.owner, confirm=True)
    assert not list(env.backups.restore_dir.iterdir())


# ------------------------------------------------------------------ ids and authorization
@pytest.mark.parametrize("bad", ["../x", "..\\..\\evil", "studioos_x", "studioos_20260101T000000Z_zzzzzzzz", "C:/a/b", "", None, 5,
                                 "studioos_20260101T000000Z_abcdef12/../../x"])
def test_backup_ids_are_strictly_validated_so_no_path_can_be_injected(env, bad):
    for call in (lambda: env.backups.verify(bad, env.people.owner),
                 lambda: env.backups.restore(bad, env.people.owner, confirm=True)):
        with pytest.raises(ValidationFailed, match="invalid backup id"):
            call()


def test_an_unknown_but_well_formed_id_is_not_found(env):
    with pytest.raises(NotFoundError):
        env.backups.verify("studioos_20260101T000000Z_abcdef12", env.people.owner)


@needs_dpapi
def test_every_backup_action_is_denied_without_the_right_verified_human(env):
    m = env.backups.create(env.people.owner)
    agent = env.agent_principal("qa_engineer")
    attempts = {
        "create": lambda w: env.backups.create(w),
        "verify": lambda w: env.backups.verify(m["backup_id"], w),
        "list": lambda w: env.backups.list(w),
        "restore": lambda w: env.backups.restore(m["backup_id"], w, confirm=True),
        "retention": lambda w: env.backups.apply_retention(w, 1),
    }
    for name, call in attempts.items():
        for who in (agent, env.people.viewer, "Vidhya", None, "system:backup" if name != "create" else None):
            with pytest.raises(DENIED):
                call(who)
    for name in ("restore", "retention"):                                                       # governance-level: owner only
        for who in (env.people.operator, env.people.approver):
            with pytest.raises(DENIED):
                attempts[name](who)
    assert len(files(env)) == 2 and not env.backups.restore_dir.exists()                        # nothing changed
    assert env.backups.create(env.identity.issue_system("backup"))["created_by"] == "system:backup"   # the named component may
    assert env.audit.query(action_prefix="policy.backup.restore", result="denied")


# ------------------------------------------------------------------ retention
@needs_dpapi
def test_retention_keeps_the_newest_verified_backups_and_never_touches_safety_backups_or_other_files(env):
    ids = [env.backups.create(env.people.owner)["backup_id"] for _ in range(4)]
    safety = env.backups.create(env.people.owner, kind="pre_restore")["backup_id"]
    stranger = env.settings.backup_dir / "notes.txt"
    stranger.write_text("not ours", encoding="utf-8")
    damaged = env.settings.backup_dir / f"{ids[0]}.sobak"
    damaged.write_bytes(damaged.read_bytes()[:100])                                         # the oldest is damaged: not "verified"
    with pytest.raises(ValidationFailed):
        env.backups.apply_retention(env.people.owner, 0)
    out = env.backups.apply_retention(env.people.owner, 2)
    assert out["kept"] == ids[:0:-1][:2] and out["removed"] == [ids[1]]                    # newest two verified kept; oldest valid removed
    assert not (env.settings.backup_dir / f"{ids[1]}.sobak").exists() and not (env.settings.backup_dir / f"{ids[1]}.manifest.json").exists()
    assert damaged.exists() and stranger.exists()                                           # damaged one and strangers untouched
    assert (env.settings.backup_dir / f"{safety}.sobak").exists()
    for bid in ids[2:] + [safety]:
        assert env.backups.verify(bid, env.people.owner)["ok"]


@needs_dpapi
def test_retention_with_fewer_backups_than_the_limit_removes_nothing(env):
    only = env.backups.create(env.people.owner)["backup_id"]
    assert env.backups.apply_retention(env.people.owner, 5) == {"kept": [only], "removed": []}


# ------------------------------------------------------------------ wiring
@needs_dpapi
def test_the_cli_creates_verifies_lists_and_restores_with_confirmation(tmp_path, monkeypatch, capsys):
    from studioos.studio.main import main
    monkeypatch.setenv("STUDIOOS_DB_PATH", str(tmp_path / "cli.db"))
    monkeypatch.setenv("STUDIOOS_BACKUP_DIR", str(tmp_path / "bk"))
    monkeypatch.setenv("STUDIOOS_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("STUDIOOS_NEW_OPERATOR_PASSPHRASE", "correct horse battery staple")
    assert main(["operator-add", "Vidhya"]) == 0
    monkeypatch.setenv("STUDIOOS_OPERATOR", "Vidhya")
    monkeypatch.setenv("STUDIOOS_OPERATOR_PASSPHRASE", "correct horse battery staple")
    assert main(["backup"]) == 0
    bid = next((tmp_path / "bk").glob("*.sobak")).stem
    capsys.readouterr()
    assert main(["backup-list"]) == 0 and bid in capsys.readouterr().out
    assert main(["backup-verify", bid]) == 0
    assert main(["backup-verify"]) == 2 and main(["restore"]) == 2
    assert main(["restore", bid]) == 2                                                      # no --yes: refused, nothing written
    assert not (tmp_path / "bk" / "restored").exists()
    assert main(["restore", bid, "--yes"]) == 0 and len(list((tmp_path / "bk" / "restored").glob("*.db"))) == 1
    assert main(["restore", "../../evil", "--yes"]) == 1
    monkeypatch.setenv("STUDIOOS_OPERATOR_PASSPHRASE", "wrong passphrase here")
    assert main(["backup"]) == 1 and len(list((tmp_path / "bk").glob("*.sobak"))) == 1
