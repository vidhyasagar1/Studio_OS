"""Phase 9 dashboards (Security and Access, Governance Overview, System Health): backend authorization of the read model and
page behaviour for signed-out, viewer, operator and owner (headless AppTest; real-browser checks live in tests/browser)."""
import json

import pytest

pytest.importorskip("streamlit")

from studioos.core.exceptions import AuthenticationError, PermissionDenied  # noqa: E402
from tests.integration.test_dashboard import db, make  # noqa: E402
from tests.integration.test_dashboard_continuation import texts  # noqa: E402
from tests.security.test_task_isolation import World  # noqa: E402

DENIED = (PermissionDenied, AuthenticationError)

SEED = '''
o.projects.create_project("Secret Strict", "private", o.people.operator)
o.tasks.create_project("Open Legacy")
'''


# ------------------------------------------------------------------ read model: backend authorization
def test_studio_wide_security_data_needs_manage_operators(orch):
    sec, p = orch.security, orch.people
    for who in (p.operator, p.approver, p.viewer, orch.agent_principal("game_designer"), orch.identity.issue_system("tester"),
                "Vidhya", None):
        for call in (lambda: sec.security_events(who), lambda: sec.permission_denials(who), lambda: sec.login_failures(who),
                     lambda: sec.operators(who)):
            with pytest.raises(DENIED):
                call()
    assert sec.security_events(p.owner) and sec.operators(p.owner)
    assert sec.login_failures(p.owner)["hours"] == 24


def test_security_read_models_contain_no_credential_material(orch):
    owner = orch.people.owner
    dump = json.dumps([orch.security.operators(owner), orch.security.security_events(owner, 500),
                       orch.security.system_health(owner), orch.identity.active_sessions(owner)], default=str)
    for needle in ("pw_hash", "salt", "kdf", "passphrase", "scrypt"):
        assert needle not in dump.lower().replace("passphrase must", ""), needle
    sid = orch.people.operator.session_id
    assert sid not in dump                                                  # full session ids never leave the service


def test_project_access_and_governance_only_cover_projects_the_caller_may_view(orch):
    w = World(orch)
    b_rows = orch.security.project_access(w.owner_b)
    assert [r["project_id"] for r in b_rows] == [w.b.id] and b_rows[0]["my_role"] == "owner"
    out_rows = orch.security.project_access(w.outsider)
    assert [r["project_id"] for r in out_rows] == []                                    # members-only: invisible
    legacy = orch.tasks.create_project("Legacy")
    assert [r["project_id"] for r in orch.security.project_access(w.outsider)] == [legacy.id]
    assert "legacy open project" in orch.security.project_access(w.outsider)[0]["warning"]
    orch.approvals.request(__import__("studioos.core.models", fromlist=["ActionCategory"]).ActionCategory.DESTRUCTIVE_OP,
                           "scoped to B", w.owner_b, project_id=w.b.id)
    assert any(a["project_id"] == w.b.id for a in orch.security.governance(w.owner_b)["pending"])
    assert not any(a["project_id"] == w.b.id for a in orch.security.governance(w.outsider)["pending"])
    assert not any(a["project_id"] == w.b.id for a in orch.security.governance(w.owner_a)["pending"])
    for who in ("Vidhya", None, orch.agent_principal("game_designer")):
        with pytest.raises(DENIED):
            orch.security.project_access(who)
        with pytest.raises(DENIED):
            orch.security.governance(who)
        with pytest.raises(DENIED):
            orch.security.system_health(who)


def test_system_health_reports_every_area_without_claiming_real_unity_validation(orch):
    h = orch.security.system_health(orch.people.viewer)                                   # any verified human may read health
    assert {"checks", "schema", "agents", "workflows", "executions", "unity", "backups", "audit_chain"} <= set(h)
    assert h["schema"]["current"] == h["schema"]["latest"] == 20 and h["schema"]["applied"][-1] == "020_director_plans_and_outcomes"
    assert h["audit_chain"]["ok"] and any(c["name"] == "audit:chain" and c["ok"] for c in h["checks"])
    assert h["unity"]["execution_enabled"] is False and "MINIMAL probe project" in h["unity"]["validation"]
    assert "validated_with_real_unity" not in h["unity"]                              # no boolean claim the app cannot back
    assert h["agents"]["by_state"] and h["backups"]["count"] == 0 and h["backups"]["integrity"] == "no backups found"


def test_health_backup_status_verifies_the_newest_backup(orch):
    from studioos.core.database import backup_database
    path = backup_database(orch.conn, orch.settings.backup_dir)
    b = orch.security.system_health(orch.people.owner)["backups"]
    assert b["count"] == 1 and b["newest"]["name"] == path.name and b["integrity"] == "ok" and b["newest"]["bytes"] > 0


# ------------------------------------------------------------------ pages
@pytest.mark.parametrize("page", ["security_access", "governance_overview", "system_health"])
@pytest.mark.parametrize("actor", ["", "viewer", "operator", "owner"])
def test_new_pages_render_for_every_kind_of_visitor(tmp_path, page, actor):
    at = make(tmp_path, page, actor=actor, seed=SEED).run()
    assert not at.exception, (page, actor, at.exception)


def test_security_page_limits_what_each_role_sees(tmp_path):
    def page(actor):
        d = tmp_path / (actor or "anon")
        d.mkdir()
        at = make(d, "security_access", actor=actor, seed=SEED).run()
        assert not at.exception, actor
        return at, " ".join(i.value for i in at.info)
    at, info = page("")
    assert "Sign in" in info and len(at.tabs) == 0
    for role in ("viewer", "operator"):
        at, info = page(role)
        assert "manage_operators" in info, role                                          # told why, nothing offered
        assert not [b for b in at.button if b.key.startswith("sa_")], role
        assert not [m for m in at.metric if m.label.startswith("Failed sign-ins")], role
    at, info = page("owner")
    assert [m for m in at.metric if m.label.startswith("Failed sign-ins")] and len(at.tabs) == 3


def test_operator_actions_need_the_confirmation_box_and_are_enforced_by_the_backend(tmp_path):
    seed = SEED + '\no.identity.create_operator("Dora Disable", "operator", "correct horse battery", o.people.owner)\n'
    at = make(tmp_path, "security_access", actor="owner", seed=seed).run()
    assert not at.exception
    at.selectbox(key="sa_op").select("Dora Disable").run()
    disable = next(b for b in at.button if b.key == "sa_disable")
    assert disable.proto.disabled                                                       # no confirmation yet
    at.checkbox(key="sa_dis_ok").check().run()
    at.button(key="sa_disable").click().run()
    assert not at.exception
    row = db(tmp_path).execute("SELECT active FROM operators WHERE name='Dora Disable'").fetchone()
    assert row[0] == 0
    assert any(b.key == "sa_enable" for b in at.button)                                  # now offered to re-enable
    evt = db(tmp_path).execute("SELECT actor, result FROM audit_log WHERE action='operator.deactivated'").fetchone()
    assert evt["actor"] == "Vidhya" and evt["result"] == "success"


def test_security_page_shows_denials_failed_logins_and_the_chain(tmp_path):
    seed = SEED + '\nfor _ in range(2):\n    try:\n        o.identity.authenticate("Oscar Operator", "wrong passphrase 123")\n    except Exception:\n        pass\n'
    at = make(tmp_path, "security_access", actor="owner", seed=seed).run()
    assert not at.exception
    assert [m.value for m in at.metric if m.label == "Failed sign-ins (24h)"] == ["2"]
    assert "Audit chain: verified" in texts(at) or any("Audit chain: verified" in s.value for s in at.success)


def test_governance_page_is_limited_to_visible_projects(tmp_path):
    seed = SEED + ('\nfrom studioos.core.models import ActionCategory as AC\n'
                   'sp = [p for p in o.tasks.list_projects() if p.name == "Secret Strict"][0]\n'
                   'o.approvals.request(AC.DESTRUCTIVE_OP, "Topsecret approval", o.people.operator, project_id=sp.id)\n')
    for actor, expect in (("operator", True), ("approver", False), ("viewer", False), ("", False)):
        d = tmp_path / (actor or "anon")
        d.mkdir()
        at = make(d, "governance_overview", actor=actor, seed=seed).run()
        assert not at.exception, actor
        assert ("Topsecret approval" in texts(at)) is expect, actor


def test_open_project_transition_needs_confirmation_and_is_hidden_from_people_who_cannot_use_it(tmp_path):
    for actor in ("viewer", "operator", ""):
        d = tmp_path / (actor or "anon")
        d.mkdir()
        at = make(d, "security_access", actor=actor, seed=SEED).run()
        assert not at.exception and not [b for b in at.button if b.key == "sa_tr_go"], actor
    owner_dir = tmp_path / "owner"
    owner_dir.mkdir()
    at = make(owner_dir, "security_access", actor="owner", seed=SEED).run()
    assert not at.exception
    assert next(b for b in at.button if b.key == "sa_tr_go").proto.disabled                 # no confirmation yet
    at.checkbox(key="sa_tr_ok").check().run()
    at.button(key="sa_tr_go").click().run()
    assert not at.exception
    row = db(owner_dir).execute("SELECT access_mode FROM projects WHERE name='Open Legacy'").fetchone()
    assert row[0] == "members"
    assert db(owner_dir).execute("SELECT actor FROM audit_log WHERE action='project.transition_to_members'").fetchone()[0] == "Vidhya"


def test_audit_integrity_panel_needs_confirmation_and_exports_a_verifiable_anchor(tmp_path):
    import json as _json
    d = tmp_path / "audit"
    d.mkdir()
    at = make(d, "security_access", actor="owner", seed=SEED).run()
    assert not at.exception
    assert next(b for b in at.button if b.key == "sa_cp_go").proto.disabled and next(b for b in at.button if b.key == "sa_anchor_go").proto.disabled
    at.checkbox(key="sa_cp_ok").check().run()
    at.button(key="sa_cp_go").click().run()
    assert not at.exception
    c = db(d)
    assert c.execute("SELECT COUNT(*) FROM audit_checkpoints WHERE kind='manual'").fetchone()[0] == 1
    assert c.execute("SELECT actor FROM audit_log WHERE action='audit.checkpoint_created'").fetchone()[0] == "Vidhya"
    at.checkbox(key="sa_cp_ok").check().run()
    at.button(key="sa_anchor_go").click().run()
    assert not at.exception and c.execute("SELECT COUNT(*) FROM audit_log WHERE action='audit.anchor_exported'").fetchone()[0] == 1
    anchor = at.session_state["sa_anchor"]
    assert "hmac" in anchor and "studioos-audit-anchor/1" in anchor
    at.text_area(key="sa_anchor_text").input(anchor).run()
    at.button(key="sa_anchor_verify").click().run()
    assert any("Anchor verified" in s.value for s in at.success)
    bad = _json.loads(anchor)
    bad["hashed_count"] += 1
    at.text_area(key="sa_anchor_text").input(_json.dumps(bad)).run()
    at.button(key="sa_anchor_verify").click().run()
    assert any("signature" in e.value for e in at.error)
    at.button(key="sa_verify").click().run()
    assert not at.exception


def test_transition_panel_shows_inventory_and_recommendations_and_applies_the_selection(tmp_path):
    d = tmp_path / "wp4"
    d.mkdir()
    seed = SEED + '\nlp = [p for p in o.tasks.list_projects() if p.name == "Open Legacy"][0]\no.tasks.create_task(lp.id, "Old work", acceptance_criteria=["x"], actor=o.people.operator)\n'
    at = make(d, "security_access", actor="owner", seed=seed).run()
    assert not at.exception
    text = " ".join(m.value for m in at.markdown) + " " + " ".join(c.value for c in at.caption)
    assert "Inventory:" in text and "lose access" in text
    keep = at.multiselect(key="sa_tr_keep")
    keep.select("Alice Approver").run()
    at.checkbox(key="sa_tr_ok").check().run()
    at.button(key="sa_tr_go").click().run()
    assert not at.exception
    c = db(d)
    assert c.execute("SELECT access_mode FROM projects WHERE name='Open Legacy'").fetchone()[0] == "members"
    roles = {r[0]: r[1] for r in c.execute("SELECT operator, role FROM project_members")}
    assert roles.get("Alice Approver") == "reviewer" and roles.get("Vidhya") == "owner"
