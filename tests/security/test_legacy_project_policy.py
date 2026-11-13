"""Project access policy.

1. New projects are members-only (every production path that creates one).
2. Existing (legacy) open projects keep their policy until an explicit, owner-approved migration: nothing migrates them silently
   (not a restart, not re-running the migrations, not signing in).
3. Anonymous callers never read private project data.
4. Every access-policy change is audited, is owner-only, is all-or-nothing, and is reversible (no data is deleted or rewritten)."""
import re
from pathlib import Path

import pytest

from studioos.core.config import Settings
from studioos.core.database import init_db
from studioos.core.exceptions import PermissionDenied, ValidationFailed
from studioos.studio.orchestrator import StudioOrchestrator
from tests.conftest import PASSPHRASE

SRC = Path(__file__).resolve().parents[2] / "src" / "studioos"


def mode(o, pid):
    return o.access.access_mode(pid)


# ---------------------------------------------------------------------------------------------- 1. new projects are members-only
def test_new_projects_are_members_only_and_the_creator_owns_them(orch):
    op = orch.people.operator
    p = orch.projects.create_project("Brand New", "d", op)
    assert mode(orch, p.id) == "members"
    assert orch.access.role_of(p.id, op.id) == "owner"
    assert p.id not in orch.insights.visible_project_ids(None)                      # anonymous cannot see it


def test_demo_data_is_members_only_too(orch):
    p = orch.seed_demo(orch.people.owner)
    assert mode(orch, p.id) == "members" and p.id not in orch.insights.visible_project_ids(None)


def test_no_production_code_creates_a_project_without_making_it_members_only():
    """The low-level TaskManager.create_project keeps the database default ('open') for legacy rows, so the only callers allowed in
    production code are the two that immediately make the project members-only. A new caller must go through ProjectService."""
    allowed = {"studio/projects.py": "self.access.bootstrap", "studio/orchestrator.py": "self.access.bootstrap"}
    callers = {}
    for f in SRC.rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        for m in re.finditer(r"\btasks\.create_project\(", text):
            callers.setdefault(f.relative_to(SRC).as_posix(), []).append(text[m.end():m.end() + 900])
    assert set(callers) == set(allowed), f"unexpected project creators: {sorted(set(callers) ^ set(allowed))}"
    for rel, bodies in callers.items():
        assert all(allowed[rel] in body for body in bodies), f"{rel}: project created without {allowed[rel]}"


# ----------------------------------------------------------------------------- 2. legacy open projects are never migrated silently
def test_a_legacy_open_project_keeps_its_policy_across_restart_and_remigration(tmp_path):
    settings = Settings(db_path=tmp_path / "d.db", agents_dir=Path(__file__).resolve().parents[2] / "agents",
                        reports_dir=tmp_path / "rep", backup_dir=tmp_path / "bk", log_dir=tmp_path / "logs",
                        unity_roots=[tmp_path / "u"], import_roots=[tmp_path / "u"], evidence_roots=[tmp_path / "u"])
    (tmp_path / "u").mkdir()
    o = StudioOrchestrator(init_db(settings.db_path), settings)
    o.bootstrap()
    legacy = o.tasks.create_project("Legacy Open")
    assert mode(o, legacy.id) == "open"
    o.close()
    for _ in range(2):                                                               # restart twice; init_db re-applies migrations
        o = StudioOrchestrator(init_db(settings.db_path), settings)
        o.bootstrap()
        assert mode(o, legacy.id) == "open", "a restart/migration silently changed a legacy project's access policy"
        assert [r["name"] for r in o.access.open_projects()] == ["Legacy Open"]
        o.close()


def test_signing_in_or_creating_other_projects_does_not_touch_a_legacy_project(orch):
    legacy = orch.tasks.create_project("Legacy Open")
    orch.projects.create_project("New One", "d", orch.people.operator)
    orch.identity.authenticate("Oscar Operator", PASSPHRASE)
    assert mode(orch, legacy.id) == "open"
    assert orch.access.members(legacy.id) == []                                       # no membership was invented


def test_the_legacy_open_project_remains_readable_signed_out_by_documented_rule_but_a_private_one_is_not(orch):
    legacy = orch.tasks.create_project("Legacy Open")
    private = orch.projects.create_project("Private", "d", orch.people.operator)
    assert orch.insights.visible_project_ids(None) == {legacy.id}
    assert private.id not in orch.insights.visible_project_ids(None)


# ----------------------------------------------------------------------- 4. explicit, owner-approved, audited, all-or-nothing, reversible
def test_the_migration_is_owner_only(orch):
    legacy = orch.tasks.create_project("Legacy Open")
    for who in (orch.people.viewer, orch.people.approver):
        with pytest.raises(PermissionDenied) as e:
            orch.access.transition_to_members(legacy.id, who, {}, confirm=True)
        assert mode(orch, legacy.id) == "open", f"{who.id} migrated a project they do not own ({e.type.__name__})"


def test_a_dry_run_changes_nothing_and_confirmation_is_required(orch):
    legacy = orch.tasks.create_project("Legacy Open")
    before = orch.audit.count()
    res = orch.access.transition_to_members(legacy.id, orch.people.owner, {"Oscar Operator": "operator"})   # no confirm
    assert res["applied"] is False and mode(orch, legacy.id) == "open"
    assert orch.access.members(legacy.id) == []
    assert orch.audit.count() == before                                              # a dry run is a report, not a change


def test_the_confirmed_migration_is_audited_applies_the_plan_and_keeps_all_data(orch):
    op, owner = orch.people.operator, orch.people.owner
    legacy = orch.tasks.create_project("Legacy Open")
    t = orch.tasks.create_task(legacy.id, "Legacy task", "d", acceptance_criteria=["c"], actor="human")
    res = orch.access.transition_to_members(legacy.id, owner, {"Oscar Operator": "operator", "Vera Viewer": "viewer"}, confirm=True)
    assert res["applied"] is True and mode(orch, legacy.id) == "members"
    assert orch.access.role_of(legacy.id, "Oscar Operator") == "operator"
    ev = orch.audit.query(action_prefix="project.transition_to_members", project_id=legacy.id)
    assert len(ev) == 1 and ev[0].actor == owner.id and ev[0].category == "governance"
    assert orch.tasks.get_task(t.id, op).title == "Legacy task"                      # nothing was deleted or rewritten
    assert legacy.id not in orch.insights.visible_project_ids(None)                  # and anonymous access is now gone


def test_a_failed_migration_changes_nothing_and_is_recorded(orch):
    legacy = orch.tasks.create_project("Legacy Open")
    with pytest.raises(ValidationFailed):
        orch.access.transition_to_members(legacy.id, orch.people.owner, {"Oscar Operator": "not-a-role"}, confirm=True)
    assert mode(orch, legacy.id) == "open" and orch.access.members(legacy.id) == []


def test_the_migration_is_reversible_by_an_owner_and_every_change_is_audited(orch):
    owner = orch.people.owner
    legacy = orch.tasks.create_project("Legacy Open")
    orch.access.transition_to_members(legacy.id, owner, {"Oscar Operator": "operator"}, confirm=True)
    orch.access.set_access_mode(legacy.id, "open", owner)                            # owner-approved rollback
    assert mode(orch, legacy.id) == "open"
    assert orch.access.role_of(legacy.id, "Oscar Operator") == "operator"            # membership history is kept
    changes = [e.details for e in orch.audit.query(action_prefix="project.access_mode_changed", project_id=legacy.id)]
    assert {(c["from"], c["to"]) for c in changes} == {("open", "members"), ("members", "open")}
    with pytest.raises(PermissionDenied):
        orch.access.set_access_mode(legacy.id, "members", orch.people.viewer)        # a viewer cannot change policy
    assert mode(orch, legacy.id) == "open"
