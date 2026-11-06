"""Phase 9: audit hash chain, correlation ids, secret redaction, session registry, operator administration."""
import json
import sqlite3

import pytest

from studioos.core import correlation
from studioos.core.database import init_db
from studioos.core.exceptions import (AuthenticationError, NotFoundError, PermissionDenied, ValidationFailed)
from studioos.core.health import run_health_checks
from studioos.governance.audit_manager import AuditManager
from tests.conftest import PASSPHRASE

DENIED = (PermissionDenied, AuthenticationError)
KEY = "sk" + "-" + "z" * 32          # built at runtime: no key-shaped literal in the repository


def person(o, name, role="operator"):
    o.identity.create_operator(name, role, PASSPHRASE, o.people.owner)
    return o.identity.authenticate(name, PASSPHRASE)


@pytest.fixture
def audit(tmp_path):
    conn = init_db(tmp_path / "audit.db")
    return AuditManager(conn), conn


# ------------------------------------------------------------------ audit hash chain
def test_chain_verifies_and_links_every_row(audit):
    a, conn = audit
    for i in range(5):
        a.log("system:test", f"test.event{i}", "thing", str(i), details={"n": i}, project_id=None)
    r = a.verify_chain()
    assert r["ok"] and r["hashed"] == 5 and r["legacy_unchained"] == 0 and r["first_break"] is None and len(r["head"]) == 64
    rows = conn.execute("SELECT prev_hash,row_hash FROM audit_log ORDER BY id").fetchall()
    assert rows[0]["prev_hash"] == "" and all(rows[i]["prev_hash"] == rows[i - 1]["row_hash"] for i in range(1, 5))
    assert len({r["row_hash"] for r in rows}) == 5


def test_editing_deleting_or_injecting_a_row_is_detected_even_if_the_triggers_are_dropped(audit):
    a, conn = audit
    for i in range(6):
        a.log("system:test", f"test.event{i}", details={"n": i})
    ids = [r[0] for r in conn.execute("SELECT id FROM audit_log ORDER BY id")]
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):          # the triggers are the first line of defence
        conn.execute("UPDATE audit_log SET actor='mallory' WHERE id=?", (ids[2],))
    conn.execute("DROP TRIGGER audit_log_no_update")
    conn.execute("DROP TRIGGER audit_log_no_delete")
    conn.execute("UPDATE audit_log SET details='{\"n\": 99}' WHERE id=?", (ids[2],))      # edit
    r = a.verify_chain()
    assert not r["ok"] and r["first_break"] == ids[2] and "content" in r["reason"]
    conn.execute("UPDATE audit_log SET details='{\"n\": 2}' WHERE id=?", (ids[2],))       # restore
    assert a.verify_chain()["ok"]
    conn.execute("DELETE FROM audit_log WHERE id=?", (ids[3],))                           # delete a middle row
    r = a.verify_chain()
    assert not r["ok"] and r["first_break"] == ids[4] and "gap" in r["reason"]


def test_an_unhashed_row_appended_after_the_anchor_is_a_break_but_legacy_rows_are_only_counted(audit):
    a, conn = audit
    conn.execute("INSERT INTO audit_log (at,actor,actor_type,category,action) VALUES ('t','legacy','user','c','old')")
    a.log("system:test", "test.first")
    r = a.verify_chain()
    assert r["ok"] and r["legacy_unchained"] == 1 and r["hashed"] == 1            # rows before the anchor are legacy, not breaks
    conn.execute("DROP TRIGGER audit_log_no_update")
    conn.execute("INSERT INTO audit_log (at,actor,actor_type,category,action) VALUES ('t','forged','user','c','injected')")
    r = a.verify_chain()
    assert not r["ok"] and "unhashed" in r["reason"]


def test_correlation_ids_tie_events_of_one_action_together(audit):
    a, conn = audit
    a.log("system:test", "test.outside")
    with correlation.scope("act-1") as cid:
        a.log("system:test", "test.one")
        with correlation.scope():                                                   # nested scope reuses the outer id
            a.log("system:test", "test.two")
    assert cid == "act-1" and correlation.current() == ""
    got = {r["action"]: r["correlation_id"] for r in conn.execute("SELECT action, correlation_id FROM audit_log")}
    assert got == {"test.outside": "", "test.one": "act-1", "test.two": "act-1"}
    assert a.verify_chain()["ok"]                                                    # the correlation id is part of the hash


def test_secrets_are_redacted_before_they_reach_the_audit_log(audit):
    a, conn = audit
    a.log("system:test", "test.secret", details={"api_key": KEY, "note": f"token={KEY}", "password": "hunter2hunter2"})
    stored = json.dumps([dict(r) for r in conn.execute("SELECT * FROM audit_log")])
    assert KEY not in stored and "hunter2hunter2" not in stored and KEY[3:14] not in stored


def test_audit_events_carry_the_documented_fields(orch):
    with correlation.scope("req-7"):
        orch.tasks.create_project("Fields")
        with pytest.raises(DENIED):
            orch.tasks.create_task(1, "x", actor="agent:nobody") if False else orch.identity.require_human(orch.people.viewer, __import__("studioos.core.identity", fromlist=["Permission"]).Permission.OPERATE)
    e = orch.audit.query(action_prefix="auth.denied")[0]
    assert e.uid and e.at and e.actor == orch.people.viewer.id and e.result == "denied" and e.correlation_id == "req-7"
    assert e.details.get("permission") == "operate" and e.details.get("reason")
    assert e.row_hash and e.actor_verified is True


def test_health_check_reports_the_chain_and_flags_a_break(orch):
    chk = {c.name: c for c in run_health_checks(orch.settings, orch.conn)}
    assert chk["audit:chain"].ok and "hashed rows" in chk["audit:chain"].detail
    orch.conn.execute("DROP TRIGGER audit_log_no_update")
    orch.conn.execute("UPDATE audit_log SET action='tampered' WHERE id=(SELECT MIN(id) FROM audit_log WHERE row_hash<>'')")
    broken = {c.name: c for c in run_health_checks(orch.settings, orch.conn)}["audit:chain"]
    assert not broken.ok and "BROKEN" in broken.detail


# ------------------------------------------------------------------ sessions
def test_sign_in_creates_a_session_and_sign_out_revokes_it_persistently(orch):
    ident = orch.identity
    p = ident.authenticate("Oscar Operator", PASSPHRASE)
    row = orch.conn.execute("SELECT * FROM operator_sessions WHERE session_id=?", (p.session_id,)).fetchone()
    assert row["operator"] == "Oscar Operator" and row["revoked_at"] is None
    ident.revoke_session(p)
    assert orch.conn.execute("SELECT revoked_at, revoke_reason FROM operator_sessions WHERE session_id=?",
                             (p.session_id,)).fetchone()["revoke_reason"] == "sign-out"
    with pytest.raises(AuthenticationError, match="signed out"):
        ident.verify(p)
    ident._revoked.clear()                                              # even if the in-memory set is lost, the registry decides
    with pytest.raises(AuthenticationError, match="signed out"):
        ident.verify(p)
    assert orch.audit.query(action_prefix="auth.signed_out")


def test_the_session_registry_is_append_only_and_revocation_is_final(orch):
    p = orch.identity.authenticate("Oscar Operator", PASSPHRASE)
    for sql in ("DELETE FROM operator_sessions", "UPDATE operator_sessions SET role='owner'",
                "UPDATE operator_sessions SET operator='Vidhya'", "UPDATE operator_sessions SET expires_at='2999-01-01'"):
        with pytest.raises(sqlite3.DatabaseError):
            orch.conn.execute(sql)
    orch.identity.revoke_session(p)
    with pytest.raises(sqlite3.DatabaseError, match="revoked session cannot change"):
        orch.conn.execute("UPDATE operator_sessions SET revoked_at=NULL WHERE session_id=?", (p.session_id,))


def test_session_inventory_needs_manage_operators_except_for_your_own(orch):
    o, ident = orch, orch.identity
    owner, op, viewer = o.people.owner, o.people.operator, o.people.viewer
    listing = ident.active_sessions(owner)
    assert listing and all(s["session_id"].endswith("...") and len(s["session_id"]) == 11 for s in listing)   # never full ids
    assert {s["operator"] for s in ident.active_sessions(owner, "Oscar Operator")} == {"Oscar Operator"}
    assert ident.active_sessions(op, op.id)                                          # your own sessions
    for who in (op, viewer):
        with pytest.raises(PermissionDenied):
            ident.active_sessions(who)                                               # everyone's sessions
        with pytest.raises(PermissionDenied):
            ident.active_sessions(who, owner.id)
    with pytest.raises(AuthenticationError):
        ident.active_sessions("Vidhya")


def test_an_administrator_can_end_every_session_of_an_operator_with_a_reason(orch):
    o = orch
    victim = person(o, "Vera Victim")
    second = o.identity.authenticate("Vera Victim", PASSPHRASE)
    with pytest.raises(ValidationFailed):
        o.identity.revoke_operator_sessions("Vera Victim", o.people.owner, "  ")
    with pytest.raises(PermissionDenied):
        o.identity.revoke_operator_sessions("Vera Victim", o.people.operator, "nope")
    assert o.identity.revoke_operator_sessions("Vera Victim", o.people.owner, "lost laptop") == 2
    for p in (victim, second):
        with pytest.raises(AuthenticationError):
            o.identity.verify(p)
    e = o.audit.query(action_prefix="operator.sessions_revoked")[0]
    assert e.details["count"] == 2 and e.details["reason"] == "lost laptop"


# ------------------------------------------------------------------ operator administration
def test_deactivation_ends_sessions_blocks_sign_in_and_reactivation_restores_it(orch):
    o = orch
    p = person(o, "Dora Disable")
    o.identity.deactivate_operator("Dora Disable", o.people.owner)
    with pytest.raises(AuthenticationError):
        o.identity.verify(p)                                                         # the old principal is dead at once
    assert o.conn.execute("SELECT revoked_at IS NOT NULL FROM operator_sessions WHERE session_id=?", (p.session_id,)).fetchone()[0]
    with pytest.raises(AuthenticationError, match="invalid operator name or passphrase"):
        o.identity.authenticate("Dora Disable", PASSPHRASE)
    with pytest.raises(PermissionDenied):
        o.identity.reactivate_operator("Dora Disable", o.people.operator)
    with pytest.raises(NotFoundError):
        o.identity.reactivate_operator("Vidhya", o.people.owner)                      # already active
    assert o.identity.reactivate_operator("Dora Disable", o.people.owner).active is True
    assert o.identity.authenticate("Dora Disable", PASSPHRASE).id == "Dora Disable"
    assert o.audit.query(action_prefix="operator.reactivated")[0].actor == o.people.owner.id


def test_a_disabled_operator_cannot_keep_working_on_projects(orch):
    o = orch
    p = o.projects.create_project("Disable test", "d", o.people.operator)
    mate = person(o, "Mick Mate")
    o.access.add_member(p.id, mate.id, "operator", o.people.operator)
    o.tasks.create_task(p.id, "works", acceptance_criteria=["x"], actor=mate)
    o.identity.deactivate_operator("Mick Mate", o.people.owner)
    with pytest.raises(AuthenticationError):
        o.tasks.create_task(p.id, "after", acceptance_criteria=["x"], actor=mate)


def test_nobody_changes_their_own_role_or_deactivates_themselves_and_roles_need_the_permission(orch):
    o = orch
    o.identity.create_operator("Second Owner", "owner", PASSPHRASE, o.people.owner)
    with pytest.raises(ValidationFailed, match="your own role"):
        o.identity.set_role("Vidhya", "viewer", o.people.owner)
    with pytest.raises(ValidationFailed, match="your own account"):
        o.identity.deactivate_operator("Vidhya", o.people.owner)
    for who in (o.people.operator, o.people.approver, o.people.viewer):
        with pytest.raises(PermissionDenied):
            o.identity.set_role("Oscar Operator", "owner", who)                         # no self-service escalation
        with pytest.raises(PermissionDenied):
            o.identity.create_operator("Eve Escalate", "owner", PASSPHRASE, who)
    assert o.identity.set_role("Oscar Operator", "approver", o.people.owner).role == "approver"
    with pytest.raises(AuthenticationError):
        o.identity.verify(o.people.operator)                                            # role changed: sign in again


def test_the_last_owner_is_protected_even_through_another_owner(orch):
    o = orch
    second = o.identity.create_operator("Second Owner", "owner", PASSPHRASE, o.people.owner)
    second_p = o.identity.authenticate("Second Owner", PASSPHRASE)
    o.identity.deactivate_operator("Vidhya", second_p)                                  # allowed: another owner remains
    with pytest.raises(ValidationFailed, match="last active owner"):
        o.identity.set_role("Second Owner", "viewer", second_p) if False else o.identity.deactivate_operator("Second Owner", second_p)
    assert second.role == "owner"


def test_permission_inspector_shows_role_permissions_projects_and_security_state(orch):
    o = orch
    p = o.projects.create_project("Inspect", "d", o.people.operator)
    info = o.identity.describe_operator("Oscar Operator", o.people.owner)
    assert info["role"] == "operator" and info["active"] and "review_tasks" in info["permissions"]
    assert "manage_operators" not in info["permissions"] and {"project_id": p.id, "role": "owner"} in info["projects"]
    assert info["active_sessions"] >= 1 and info["failed_attempts"] == 0
    assert o.identity.describe_operator("Oscar Operator", o.people.operator)["name"] == "Oscar Operator"   # yourself
    with pytest.raises(PermissionDenied):
        o.identity.describe_operator("Vidhya", o.people.operator)
    assert "pw_hash" not in info and "salt" not in info and "kdf" not in info                             # no credential material
    with pytest.raises(NotFoundError):
        o.identity.describe_operator("Nobody Here", o.people.owner)


def test_failed_logins_lock_the_account_are_audited_and_never_record_the_passphrase(orch):
    o = orch
    person(o, "Larry Lockout")
    guess = "wrong-passphrase-guess-1"
    for _ in range(5):
        with pytest.raises(AuthenticationError, match="invalid operator name or passphrase"):
            o.identity.authenticate("Larry Lockout", guess)
    with pytest.raises(AuthenticationError, match="temporarily locked"):
        o.identity.authenticate("Larry Lockout", PASSPHRASE)                            # even the right one while locked
    failed = o.audit.query(action_prefix="auth.failed")
    assert len(failed) >= 5 and all(e.result == "denied" for e in failed)
    assert o.audit.query(action_prefix="auth.locked_out")
    dump = json.dumps([dict(r) for r in o.conn.execute("SELECT * FROM audit_log")])
    assert guess not in dump and PASSPHRASE not in dump
    assert o.identity.describe_operator("Larry Lockout", o.people.owner)["locked_until"]


def test_values_under_credential_like_keys_are_redacted_but_counters_are_kept():
    from studioos.core.logging_config import is_sensitive_key, redact_obj
    out = redact_obj({"password": "plain", "api_key": "k", "token": "t", "nested": {"access_token": "a"}, "session_id": "s",
                      "tokens_used": 120, "max_tokens": 5, "note": "hello", "empty": ""})
    assert out["password"] == out["api_key"] == out["token"] == out["nested"]["access_token"] == out["session_id"] == "[REDACTED]"
    assert out["tokens_used"] == 120 and out["max_tokens"] == 5 and out["note"] == "hello" and out["empty"] == ""
    assert is_sensitive_key("Authorization") and not is_sensitive_key("tokens_used") and not is_sensitive_key(7)
