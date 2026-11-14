"""Critical issue A: human identity verification. Reproduces the audit's probes and proves they now fail."""
import dataclasses
import sqlite3
from datetime import timedelta

import pytest

from studioos.core.database import init_db, utcnow
from studioos.core.exceptions import (AuthenticationError, NotFoundError, PermissionDenied,
                                      ValidationFailed)
from studioos.core.identity import (ROLE_PERMISSIONS, IdentityService, Permission, Principal,
                                    PrincipalType, actor_name)
from studioos.core.models import ActionCategory as AC, MemoryScope as MS, TaskStatus as S
from tests.conftest import PASSPHRASE, make_people


class Clock:
    def __init__(self):
        self.now = utcnow()

    def __call__(self):
        return self.now


@pytest.fixture
def ident(conn):
    c = Clock()
    i = IdentityService(conn, clock=c)
    i.clock_ctl = c
    return i


# The exact names the Phase 1 audit showed being accepted as humans.
AUDIT_NAMES = ["Claude", "claude-code", "Agent Smith", "agent_007", "ai-assistant", "AI Assistant",
               "workflow-engine", "release_manager", "CEO Agent", "automation", "Vidhya"]


@pytest.mark.parametrize("name", AUDIT_NAMES)
def test_audit_names_have_no_authority_as_strings(orch, name):
    """Original vulnerability: is_human_identity(name) was True for all of these."""
    ap = orch.approvals.request(AC.DESTRUCTIVE_OP, "rm", "agent:x")
    with pytest.raises(AuthenticationError, match="not proof of identity"):
        orch.approvals.decide(ap.id, True, name)
    with pytest.raises(AuthenticationError):
        orch.memory.verify(1, name)
    with pytest.raises(AuthenticationError):
        orch.budget.set_approved_budget(orch.tasks.create_project("p").id, 10, name)
    with pytest.raises(AuthenticationError):
        orch.executions.verify(1, name)


@pytest.mark.parametrize("name", ["Claude", "claude-code", "Agent Smith", "agent_007", "ai-assistant",
                                  "AI Assistant", "workflow-engine", "automation", "system", "bot",
                                  "Admin", "root", "Human"])
def test_impersonating_names_cannot_become_operators(ident, name):
    with pytest.raises(ValidationFailed, match="reserved|operator name"):
        ident.create_operator(name, "owner", PASSPHRASE)


def test_bootstrap_rules(ident):
    assert ident.operator_count() == 0
    with pytest.raises(ValidationFailed, match="owner"):
        ident.create_operator("Vidhya", "operator", PASSPHRASE)
    ident.create_operator("Vidhya", "owner", PASSPHRASE)
    owner = ident.authenticate("Vidhya", PASSPHRASE)
    with pytest.raises(AuthenticationError):                      # no unauthenticated 2nd operator
        ident.create_operator("Mallory", "owner", PASSPHRASE, None)
    with pytest.raises(AuthenticationError):
        ident.create_operator("Mallory", "owner", PASSPHRASE, "Vidhya")
    ident.create_operator("Oscar Operator", "operator", PASSPHRASE, owner)
    op = ident.authenticate("Oscar Operator", PASSPHRASE)
    with pytest.raises(PermissionDenied):                         # only owners manage operators
        ident.create_operator("Eve", "owner", PASSPHRASE, op)


@pytest.mark.parametrize("pw", ["", "short", "aaaaaaaaaaaaaaaa", "12345678901"])
def test_weak_passphrases_rejected(ident, pw):
    with pytest.raises(ValidationFailed, match="passphrase"):
        ident.create_operator("Vidhya", "owner", pw)


def test_passphrase_is_hashed_not_stored(ident, conn):
    ident.create_operator("Vidhya", "owner", PASSPHRASE)
    row = conn.execute("SELECT * FROM operators").fetchone()
    blob = b"".join(bytes(row[k]) if isinstance(row[k], (bytes, memoryview)) else str(row[k]).encode()
                    for k in row.keys())
    assert PASSPHRASE.encode() not in blob and len(bytes(row["pw_hash"])) == 32 and len(bytes(row["salt"])) == 16
    assert row["kdf"].startswith("scrypt")


def test_authentication_failures_are_generic_locked_and_audited(conn):
    clock = Clock()
    from studioos.governance.audit_manager import AuditManager
    audit = AuditManager(conn)
    i = IdentityService(conn, audit=audit, clock=clock)
    audit.identity = i
    i.create_operator("Vidhya", "owner", PASSPHRASE)
    messages = set()
    for name, pw in (("Vidhya", "wrong passphrase!!"), ("Nobody Here", PASSPHRASE)):
        with pytest.raises(AuthenticationError) as e:
            i.authenticate(name, pw)
        messages.add(str(e.value))
    assert len(messages) == 1                                     # no user enumeration
    for _ in range(4):
        with pytest.raises(AuthenticationError):
            i.authenticate("Vidhya", "wrong passphrase!!")
    with pytest.raises(AuthenticationError, match="locked"):      # 5 failures -> lockout
        i.authenticate("Vidhya", PASSPHRASE)
    clock.now += timedelta(minutes=16)
    assert i.authenticate("Vidhya", PASSPHRASE).id == "Vidhya"
    actions = [e.action for e in audit.recent(50)]
    assert "auth.failed" in actions and "auth.locked_out" in actions and "auth.succeeded" in actions
    assert PASSPHRASE not in str([e.details for e in audit.recent(50)])


def test_forged_and_tampered_principals_fail_verification(orch):
    ident, p = orch.identity, orch.people
    agent = orch.agent_principal("qa_engineer")
    forgeries = {
        "hand-built human": Principal("Vidhya", PrincipalType.HUMAN, "owner", "abc", p.owner.issued_at,
                                      p.owner.expires_at, "0" * 64),
        "agent relabelled human": dataclasses.replace(agent, id="Vidhya", type=PrincipalType.HUMAN, role="owner"),
        "role escalated": dataclasses.replace(p.operator, role="owner"),
        "expiry extended": dataclasses.replace(p.operator, expires_at="2999-01-01T00:00:00+00:00"),
        "different identity, valid tag": dataclasses.replace(p.viewer, id="Vidhya"),
    }
    for label, forged in forgeries.items():
        assert not ident.is_valid(forged), label
        with pytest.raises(AuthenticationError):
            ident.require_human(forged, Permission.APPROVE_REQUESTS)
    ap = orch.approvals.request(AC.DESTRUCTIVE_OP, "rm", "agent:x")
    with pytest.raises(AuthenticationError):
        orch.approvals.decide(ap.id, True, forgeries["role escalated"])


def test_agent_and_system_principals_never_hold_human_authority(orch):
    ident = orch.identity
    for who in (orch.agent_principal("ceo_studio_director"), ident.issue_system("scheduler")):
        assert ident.permissions_of(who) == frozenset()
        for perm in Permission:
            with pytest.raises(PermissionDenied, match="verified human"):
                ident.require_human(who, perm)
    assert ident.require_agent(orch.agent_principal("qa_engineer")) == "qa_engineer"
    with pytest.raises(PermissionDenied):
        ident.require_agent(orch.people.owner)


def test_role_matrix(orch):
    p, ident = orch.people, orch.identity
    expectations = {
        p.owner: set(Permission),
        p.approver: {Permission.OPERATE, Permission.REVIEW_TASKS, Permission.ATTEST_AI, Permission.VERIFY_RESULTS,
                     Permission.VERIFY_MEMORY, Permission.WRITE_STUDIO_MEMORY, Permission.APPROVE_REQUESTS,
                     Permission.APPROVE_BUDGET, Permission.RECORD_EXPENDITURE},
        p.operator: {Permission.OPERATE, Permission.REVIEW_TASKS, Permission.ATTEST_AI, Permission.VERIFY_RESULTS},
        p.viewer: set(),
    }
    for who, allowed in expectations.items():
        for perm in Permission:
            if perm in allowed:
                assert ident.require_human(who, perm) is who
            else:
                with pytest.raises(PermissionDenied, match="lacks permission"):
                    ident.require_human(who, perm)
    assert Permission.CHANGE_GOVERNANCE.value not in ROLE_PERMISSIONS["approver"]


def test_sessions_expire_revoke_and_follow_current_role(ident):
    ident.create_operator("Vidhya", "owner", PASSPHRASE)
    owner = ident.authenticate("Vidhya", PASSPHRASE)
    ident.create_operator("Oscar Operator", "operator", PASSPHRASE, owner)
    op = ident.authenticate("Oscar Operator", PASSPHRASE)
    ident.require_human(op, Permission.REVIEW_TASKS)
    ident.set_role("Oscar Operator", "viewer", owner)                 # demotion takes effect immediately
    with pytest.raises(AuthenticationError, match="role changed|no longer"):
        ident.require_human(op, Permission.REVIEW_TASKS)
    ident.set_role("Oscar Operator", "operator", owner)
    fresh = ident.authenticate("Oscar Operator", PASSPHRASE)
    ident.deactivate_operator("Oscar Operator", owner)                # deactivation too
    assert not ident.is_valid(fresh)
    with pytest.raises(AuthenticationError):
        ident.authenticate("Oscar Operator", PASSPHRASE)
    ident.revoke_session(owner)
    with pytest.raises(AuthenticationError, match="signed out"):
        ident.verify(owner)
    again = ident.authenticate("Vidhya", PASSPHRASE)
    ident.clock_ctl.now += timedelta(hours=9)
    with pytest.raises(AuthenticationError, match="expired"):
        ident.verify(again)


def test_last_owner_cannot_be_removed(ident):
    ident.create_operator("Vidhya", "owner", PASSPHRASE)
    owner = ident.authenticate("Vidhya", PASSPHRASE)
    with pytest.raises(ValidationFailed, match="last active owner"):
        ident.deactivate_operator("Vidhya", owner)
    with pytest.raises(ValidationFailed, match="last active owner"):
        ident.set_role("Vidhya", "viewer", owner)
    with pytest.raises(NotFoundError):
        ident.deactivate_operator("Ghost", owner)


def test_every_governed_operation_requires_a_verified_principal(orch):
    """The five spec'd areas, plus gate changes and expenditure, all refuse the audit's identities."""
    o, p = orch, orch.people
    proj = o.tasks.create_project("P")
    t = o.tasks.create_task(proj.id, "T", acceptance_criteria=["c"], assignee_agent_id="game_designer")
    o.tasks.submit(t.id)
    o.tasks.refresh(proj.id)
    o.tasks.transition(t.id, S.IN_PROGRESS, "x")
    o.tasks.transition(t.id, S.REVIEW, "x")
    intruders = ["Claude", "Vidhya", "agent:game_designer", o.agent_principal("game_designer"),
                 o.identity.issue_system("scheduler")]
    for who in intruders:
        with pytest.raises(PermissionDenied):
            o.tasks.transition(t.id, S.COMPLETED, who)                       # task review
        with pytest.raises(PermissionDenied):
            o.tasks.set_approval_requirement(t.id, AC.PURCHASE, who, "r")    # gate change
        with pytest.raises(PermissionDenied):
            o.budget.set_approved_budget(proj.id, 5, who)                    # budget approval
        with pytest.raises(PermissionDenied):
            o.memory.create(MS.STUDIO, "policy", "k", "v", principal=who)    # studio memory
        with pytest.raises(PermissionDenied):
            o.identity.create_operator("Eve", "owner", PASSPHRASE, who)
    assert o.tasks.get_task(t.id).status == S.REVIEW and o.budget.summary(proj.id).approved is None
    assert o.tasks.transition(t.id, S.COMPLETED, p.operator).status == S.COMPLETED


def test_actor_name_is_label_only(orch):
    assert actor_name("agent:x") == "agent:x" and actor_name(orch.people.owner) == "Vidhya"
    # a string label is accepted for plain attribution (unverified) but is visibly marked unverified
    orch.tasks.create_project("P2", actor="Claude")
    e = orch.audit.query(action_prefix="project.created")[0]
    assert e.actor == "Claude" and e.actor_verified is False


def test_upgrade_from_phase1_schema_preserves_data(tmp_path):
    """A v5 database (Phase 1) upgrades to v6 without losing rows."""
    from studioos.core import migrations
    from studioos.core.database import connect
    c = connect(tmp_path / "v5.db")
    files = [f for f in migrations.discover() if int(f.stem[:3]) <= 5]
    work = tmp_path / "mig5"
    work.mkdir()
    for f in files:
        (work / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    migrations.migrate(c, work)
    assert migrations.current_version(c) == 5
    c.execute("INSERT INTO projects (name,created_at) VALUES ('old','t')")
    c.execute("INSERT INTO audit_log (at,actor,actor_type,category,action) VALUES ('t','a','user','c','old')")
    assert migrations.migrate(c) == ["006_hardening", "007_workforce", "008_orchestration", "009_governance_ii",
                                     "010_memory_ii", "011_production", "012_project_access", "013_security_ops", "014_money_guards", "015_provider_permissions", "016_audit_query_indexes", "017_audit_integrity", "018_money_minor_units", "019_provider_activations", "020_director_plans_and_outcomes", "021_soft_delete"]
    assert migrations.current_version(c) == 21
    assert c.execute("SELECT name FROM projects").fetchone()[0] == "old"
    assert c.execute("SELECT actor_verified FROM audit_log").fetchone()[0] == 0
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        c.execute("DELETE FROM audit_log")


def test_health_flags_overly_broad_allowed_folders(tmp_path):
    from studioos.core.config import Settings
    from studioos.core.health import run_health_checks
    good = Settings(db_path=tmp_path / "d.db", log_dir=tmp_path / "l", backup_dir=tmp_path / "b")
    assert {c.name: c for c in run_health_checks(good)}["fs_roots_narrow"].ok
    from pathlib import Path
    from studioos.core.config import PROJECT_ROOT
    for broad in (Path(tmp_path.anchor), Path.home(), PROJECT_ROOT, PROJECT_ROOT.parent):
        bad = Settings(db_path=tmp_path / "d.db", log_dir=tmp_path / "l", backup_dir=tmp_path / "b",
                       import_roots=[broad])
        chk = {c.name: c for c in run_health_checks(bad)}["fs_roots_narrow"]
        assert not chk.ok and "too broad" in chk.detail, broad
