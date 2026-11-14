"""WP2: studio-level policy actions (STUDIO_ACTIONS). One negative test per key against every kind of unauthorized principal, a
positive path, audit evidence, and a completeness check against the table."""
import pytest

from studioos.core.exceptions import AuthenticationError, PermissionDenied
from studioos.core.models import AgentState as A
from studioos.governance.policy_manager import STUDIO_ACTIONS
from tests.conftest import PASSPHRASE

DENIED = (PermissionDenied, AuthenticationError)
FAKE_BACKUP = "studioos_20260101T000000Z_abcdef12"


def principals(o):
    """Every kind of caller; `allowed` names the ones a key may let through (checked separately)."""
    return {"operator": o.people.operator, "approver": o.people.approver, "viewer": o.people.viewer, "owner": o.people.owner,
            "agent": o.agent_principal("game_designer"), "system-scheduler": o.identity.issue_system("scheduler"),
            "system-workflow": o.identity.issue_system("workflow"), "system-registry": o.identity.issue_system("registry"),
            "name-string": "Vidhya", "none": None}


def cases(o):
    """key -> (callable taking a principal, who must be refused, who is allowed)"""
    lc = o.agents.lifecycle
    lc.transition("marketing_agent", A.PAUSED, o.people.operator, "setup")          # something to restore
    P = principals(o)
    everyone = set(P)
    return {
        "operator.create": (lambda who: o.identity.create_operator("Zed Newbie", "viewer", PASSPHRASE, who),
                            everyone - {"owner"}, "owner"),
        "operator.deactivate": (lambda who: o.identity.deactivate_operator("Oscar Operator", who), everyone - {"owner"}, "owner"),
        "operator.reactivate": (lambda who: o.identity.reactivate_operator("Oscar Operator", who), everyone - {"owner"}, "owner"),
        "operator.set_role": (lambda who: o.identity.set_role("Oscar Operator", "approver", who), everyone - {"owner"}, "owner"),
        "operator.revoke_sessions": (lambda who: o.identity.revoke_operator_sessions("Oscar Operator", who, "x"),
                                     everyone - {"owner"}, "owner"),
        "operator.inspect": (lambda who: o.identity.describe_operator("Vidhya", who), everyone - {"owner"}, "owner"),
        "operator.sessions": (lambda who: o.identity.active_sessions(who, "Vidhya"), everyone - {"owner"}, "owner"),
        "agent.lifecycle.restore": (lambda who: lc.transition("marketing_agent", A.READY, who),
                                    everyone - {"operator", "approver", "owner", "system-registry"}, "operator"),
        "agent.lifecycle.runtime_move": (lambda who: lc.transition("qa_engineer", A.BUSY, who),
                                         {"viewer", "agent", "name-string", "none"}, "system-scheduler"),
        "audit.verify": (lambda who: o.audit.verify_integrity_as(who),
                         {"operator", "approver", "viewer", "agent", "name-string", "none"}, "owner"),
        "audit.checkpoint": (lambda who: o.audit.create_checkpoint(who), everyone - {"owner"}, "owner"),
        "audit.export": (lambda who: o.audit.export_anchor(who), everyone - {"owner"}, "owner"),
        "settings.log_level": (lambda who: o.set_log_level("INFO", who),
                               {"viewer", "agent", "system-scheduler", "system-workflow", "system-registry", "name-string", "none"},
                               "operator"),
        "settings.demo_data": (lambda who: o.seed_demo(who),
                               {"viewer", "agent", "system-scheduler", "system-workflow", "system-registry", "name-string", "none"},
                               "operator"),
        # backups: the positive paths and the DPAPI behaviour are covered in test_wp6_backup.py
        "backup.create": (lambda who: o.backups.create(who), {"viewer", "agent", "system-scheduler", "system-workflow",
                                                              "system-registry", "name-string", "none"}, "operator"),
        "backup.verify": (lambda who: o.backups.verify(FAKE_BACKUP, who), {"viewer", "agent", "system-scheduler", "system-workflow",
                                                                           "system-registry", "name-string", "none"}, "operator"),
        "backup.list": (lambda who: o.backups.list(who), {"viewer", "agent", "system-scheduler", "system-workflow",
                                                          "system-registry", "name-string", "none"}, "operator"),
        "backup.restore": (lambda who: o.backups.restore(FAKE_BACKUP, who, confirm=True), everyone - {"owner"}, "owner"),
        "workspace.reset": (lambda who: o.deletion.reset_inventory(who), everyone - {"owner"}, "owner"),
        "backup.retention": (lambda who: o.backups.apply_retention(who, 1), everyone - {"owner"}, "owner"),
        "workflow.register_definitions": (lambda who: o.workflows.register_definitions(who),
                                          everyone - {"owner", "system-workflow"}, "system-workflow"),
    }


def test_every_studio_action_has_a_negative_test(orch):
    assert set(cases(orch)) == set(STUDIO_ACTIONS)


def test_unauthorized_callers_are_refused_and_every_denial_is_audited_under_the_action_key(orch):
    o = orch
    P = principals(o)
    for key, (call, refused, _) in cases(o).items():
        for kind in sorted(refused):
            before = len(o.audit.query(action_prefix=f"policy.{key}", result="denied", limit=5000))
            try:
                call(P[kind])
            except DENIED:
                pass
            else:
                pytest.fail(f"{key} did not refuse a {kind} caller")
            after = len(o.audit.query(action_prefix=f"policy.{key}", result="denied", limit=5000))
            assert after == before + 1, (key, kind)
    assert [x.role for x in o.identity.list_operators() if x.name == "Oscar Operator"] == ["operator"]       # nothing changed
    assert o.agents.lifecycle.state("marketing_agent") is A.PAUSED


def test_agents_are_refused_every_studio_action_and_system_principals_only_their_named_components(orch):
    o = orch
    P = principals(o)
    for key, (call, _, _) in cases(o).items():
        spec = STUDIO_ACTIONS[key]
        assert spec.agents is False
        with pytest.raises(DENIED):
            call(P["agent"])
    assert STUDIO_ACTIONS["workflow.register_definitions"].system_components == ("workflow",)
    assert STUDIO_ACTIONS["agent.lifecycle.restore"].system_components == ("registry",)
    assert all(s.system_components is None for k, s in STUDIO_ACTIONS.items() if k.startswith(("operator.", "settings.")))
    assert STUDIO_ACTIONS["audit.checkpoint"].system_components == ("audit", "backup")


def test_authorized_callers_succeed_and_allowed_decisions_are_audited(orch):
    o = orch
    P = principals(o)
    o.identity.create_operator("Dora Disable", "operator", PASSPHRASE, P["owner"])
    assert o.identity.describe_operator("Dora Disable", P["owner"])["role"] == "operator"
    assert o.identity.active_sessions(P["owner"], "Dora Disable") == []
    assert o.identity.set_role("Dora Disable", "viewer", P["owner"]).role == "viewer"
    assert o.identity.revoke_operator_sessions("Dora Disable", P["owner"], "test") == 0
    o.identity.deactivate_operator("Dora Disable", P["owner"])
    assert o.identity.reactivate_operator("Dora Disable", P["owner"]).active is True
    lc = o.agents.lifecycle
    lc.transition("marketing_agent", A.PAUSED, P["operator"])
    assert lc.transition("marketing_agent", A.READY, P["system-registry"]).lifecycle_state is A.READY      # registry only
    lc.transition("marketing_agent", A.PAUSED, P["operator"])
    assert lc.transition("marketing_agent", A.READY, P["operator"]).lifecycle_state is A.READY
    assert lc.transition("qa_engineer", A.BUSY, P["system-scheduler"]).lifecycle_state is A.BUSY
    assert lc.transition("qa_engineer", A.READY, P["operator"]).lifecycle_state is A.READY
    assert o.set_log_level("WARNING", P["operator"]) == "WARNING"
    assert o.seed_demo(P["operator"]).is_demo
    assert o.workflows.register_definitions(P["owner"]) is not None
    with pytest.raises(TypeError):                                                # no implicit system authority: the actor is required
        o.workflows.register_definitions()
    assert o.workflows.register_definitions(P["system-workflow"]) is not None
    for key in ("operator.create", "operator.set_role", "agent.lifecycle.restore", "settings.log_level", "settings.demo_data",
                "workflow.register_definitions"):
        assert o.audit.query(action_prefix=f"policy.{key}", result="success"), key
    assert not o.audit.query(action_prefix="policy.agent.lifecycle.runtime_move", result="success")      # frequent: not audited per move


def test_unknown_studio_action_is_denied_and_audited(orch):
    with pytest.raises(PermissionDenied, match="denied by default"):
        orch.policy.authorize_studio("operator.teleport", orch.people.owner)
    e = orch.audit.query(action_prefix="policy.operator.teleport")[0]
    assert e.result == "denied" and e.details["rule"] == "default_deny"


def test_a_forged_principal_cannot_use_a_studio_action(orch):
    from dataclasses import replace
    forged = replace(orch.people.viewer, id="Vidhya", role="owner")
    with pytest.raises(AuthenticationError):
        orch.identity.create_operator("Mallory Intruder", "owner", PASSPHRASE, forged)
    assert "Mallory Intruder" not in [x.name for x in orch.identity.list_operators()]
