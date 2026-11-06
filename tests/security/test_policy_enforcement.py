"""Regression tests for each centrally enforced boundary (PolicyManager.enforce), plus an inventory test that fails when a
new direct path-resolution bypass appears. Default deny, verified principal, project awareness, auditable decisions."""
import re
import subprocess
from pathlib import Path

import pytest

from studioos.core.exceptions import (ApprovalRequired, AuthenticationError, PermissionDenied, ProviderError)
from studioos.core.models import ActionCategory, MemoryScope, ProviderStatus, TaskStatus as S
from studioos.integrations.git import GitInspector
from tests.conftest import PASSPHRASE

SRC = Path(__file__).resolve().parents[2] / "src" / "studioos"
DENIED = (PermissionDenied, AuthenticationError)


def audit_denied(o, rule_prefix: str):
    return [e for e in o.audit.query(action_prefix=f"policy.{rule_prefix}") if e.result == "denied"]


# ---------------------------------------------------------------- default deny
def test_unconfigured_actions_are_denied_and_audited(orch):
    d = orch.policy.evaluate("telemetry", "upload", principal=orch.people.owner)
    assert not d.allowed and d.rule == "default_deny"
    with pytest.raises(PermissionDenied, match="denied by default"):
        orch.policy.enforce("telemetry", "upload", principal=orch.people.owner)
    assert audit_denied(orch, "telemetry.upload")


def test_the_rule_table_is_the_documented_inventory(orch):
    assert sorted(orch.policy._rules) == sorted([
        ("agent", "execute_task"), ("budget", "change"), ("data", "read_memory"), ("external", "activate_api"),
        ("external", "communicate"), ("external", "transfer_data"), ("filesystem", "read"), ("git", "operate"),
        ("production", "admin"), ("production", "contribute"), ("production", "execute"), ("production", "operate"),
        ("production", "review"), ("production", "view"), ("project", "modify"), ("provider", "use"),
        ("publishing", "publish"), ("release", "mark_candidate"), ("release", "prepare"), ("spending", "record"),
        ("spending", "reserve"), ("task", "schedule"), ("unity", "asset_update"), ("unity", "execute"),
        ("unity", "inspect"), ("unity", "record_build"), ("unity", "register")])


def test_external_and_publishing_rules_always_deny(orch):
    for domain, action in (("external", "activate_api"), ("external", "communicate"), ("external", "transfer_data"),
                           ("publishing", "publish")):
        d = orch.policy.evaluate(domain, action, principal=orch.people.owner)
        assert not d.allowed and d.requires_approval is not None


# ---------------------------------------------------------------- provider.use
def test_provider_use_goes_through_policy_and_is_audited(orch):
    p = orch.tasks.create_project("Prov")
    t = orch.tasks.create_task(p.id, "T", acceptance_criteria=["x"], assignee_agent_id="game_designer")
    orch.tasks.submit(t.id)
    orch.tasks.refresh(p.id)
    r = orch.scheduler.run(p.id, orch.people.operator, provider="external_api")          # disabled external provider
    assert r["results"][0]["status"] == "failed"
    ex = orch.executions.list_for_task(t.id)[0]
    assert "refused by policy" in ex.error and ex.ai_executed is False
    assert audit_denied(orch, "provider.use")
    ok = orch.tasks.create_task(p.id, "T2", acceptance_criteria=["x"], assignee_agent_id="game_designer")
    orch.tasks.submit(ok.id)
    orch.tasks.refresh(p.id)
    orch.scheduler.run(p.id, orch.people.operator, provider="deterministic", limit=5)
    assert [e for e in orch.audit.query(action_prefix="policy.provider.use") if e.result == "success"]


def test_a_provider_that_reports_unavailable_is_never_called(orch):
    from studioos.providers.base import AIProvider, ProviderResult
    called = []

    class Down(AIProvider):
        name = "down"

        def status(self):
            return ProviderStatus.ERROR

        def execute(self, request):
            called.append(1)
            return ProviderResult(provider="down", status="executed", text="x")

    orch.providers.register(Down())
    p = orch.tasks.create_project("Down")
    t = orch.tasks.create_task(p.id, "T", acceptance_criteria=["x"], assignee_agent_id="game_designer")
    orch.tasks.submit(t.id)
    orch.tasks.refresh(p.id)
    r = orch.scheduler.run(p.id, orch.people.operator, provider="down")
    assert called == [] and r["results"][0]["status"] == "failed"


def test_external_providers_need_activation_even_when_reported_available(orch):
    d = orch.policy.evaluate("provider", "use", principal=orch.people.owner, resource="x",
                             attrs={"status": ProviderStatus.AVAILABLE, "external": True})
    assert not d.allowed and d.requires_approval == ActionCategory.EXTERNAL_API_ACTIVATION


# ---------------------------------------------------------------- filesystem.read
def test_filesystem_read_needs_a_verified_non_agent_operator_and_is_audited(orch, sandbox):
    (sandbox.unity / "G" / "Assets").mkdir(parents=True)
    ok = orch.policy.resolve_path(orch.people.operator, "unity", str(sandbox.unity / "G"), must_be="dir")
    assert ok == (sandbox.unity / "G").resolve()
    for who in ("Vidhya", None, orch.agent_principal("qa_engineer"), orch.people.viewer):
        with pytest.raises(DENIED):
            orch.policy.resolve_path(who, "unity", str(sandbox.unity / "G"), must_be="dir")
    with pytest.raises(PermissionDenied, match="outside the allowed"):
        orch.policy.resolve_path(orch.people.owner, "unity", str(sandbox.outside), must_be="dir")
    assert audit_denied(orch, "filesystem.read")


def test_no_service_resolves_user_paths_without_the_policy_door():
    """Inventory of direct `fs.resolve(` calls. Each allowed file is reviewed: fs_policy defines it, policy_manager is the
    door, registry/runner only re-validate paths that an authorized caller already passed through the door."""
    allowed = {"core/fs_policy.py", "governance/policy_manager.py", "integrations/unity/registry.py",
               "integrations/unity/runner.py"}
    found = set()
    for f in SRC.rglob("*.py"):
        if re.search(r"\bfs\.resolve\(", f.read_text(encoding="utf-8")):
            found.add(f.relative_to(SRC).as_posix())
    assert found <= allowed, f"new direct path resolution outside the policy door: {sorted(found - allowed)}"


# ---------------------------------------------------------------- git.operate
def test_git_commands_are_decided_centrally(orch, tmp_path):
    subprocess.run(["git", "init", "-b", "develop"], cwd=tmp_path, check=True, capture_output=True)
    g = GitInspector(tmp_path).bind(orch.policy, orch.people.operator)
    g.run_readonly("status", "--porcelain")
    for needs_approval in (("push", "origin", "main"), ("reset", "--hard"), ("clean", "-fd")):
        with pytest.raises(ApprovalRequired):                                               # decided by policy
            g.run_readonly(*needs_approval)
    with pytest.raises(PermissionDenied, match="not allowed"):                              # policy allows, allowlist refuses
        g.run_readonly("commit", "-m", "x")
    for who in ("Vidhya", None, orch.agent_principal("release_manager"), orch.people.viewer):
        with pytest.raises(DENIED):
            GitInspector(tmp_path).bind(orch.policy, who).run_readonly("status", "--porcelain")
    assert audit_denied(orch, "git.operate")
    with pytest.raises(PermissionDenied, match="not allowed"):                              # allowlist still applies
        g.run_readonly("config", "--list")


# ---------------------------------------------------------------- unity.record_build
def test_unity_record_build_is_human_and_project_aware(orch, sandbox):
    strict = orch.projects.create_project("Rec", "", orch.people.operator)
    for who in ("agent:release_manager", orch.agent_principal("release_manager"), orch.people.viewer, None):
        with pytest.raises(DENIED):
            orch.unity.record_build(strict.id, "1.0.0", "planned", who)
    with pytest.raises(PermissionDenied, match="not a member"):
        orch.unity.record_build(strict.id, "1.0.0", "planned", orch.people.approver)
    assert orch.unity.record_build(strict.id, "1.0.0", "planned", orch.people.operator).status == "planned"
    assert audit_denied(orch, "unity.record_build")


# ---------------------------------------------------------------- project.modify
def test_project_status_changes_need_a_verified_authorized_human(orch):
    p = orch.tasks.create_project("Mod")
    for who in ("Vidhya", None, orch.agent_principal("qa_engineer"), orch.people.viewer):
        with pytest.raises(DENIED):
            orch.tasks.set_project_status(p.id, "archived", who)
    assert orch.tasks.get_project(p.id).status == "active"
    assert orch.tasks.set_project_status(p.id, "on_hold", orch.people.operator).status == "on_hold"
    assert orch.tasks.set_project_status(p.id, "archived", orch.people.operator).status == "archived"   # from on_hold
    assert orch.tasks.set_project_status(p.id, "active", orch.people.operator).status == "active"
    assert audit_denied(orch, "project.modify")
    strict = orch.projects.create_project("StrictMod", "", orch.people.operator)
    with pytest.raises(PermissionDenied, match="not a member"):
        orch.tasks.set_project_status(strict.id, "archived", orch.people.approver)


# ---------------------------------------------------------------- data.read_memory
def test_project_memory_reads_with_a_principal_need_membership(orch):
    strict = orch.projects.create_project("Mem", "", orch.people.operator)
    orch.memory.create(MemoryScope.PROJECT, "game_design", "k", "secret plan", principal=orch.people.operator,
                       project_id=strict.id, title="Plan")
    assert [e.title for e in orch.memory.retrieve(project_id=strict.id, principal=orch.people.operator)] == ["Plan"]
    for who in (orch.people.approver, orch.people.viewer):
        with pytest.raises(PermissionDenied, match="not a member"):
            orch.memory.retrieve(project_id=strict.id, principal=who)
    with pytest.raises(DENIED):
        orch.memory.retrieve(project_id=strict.id, principal="Vidhya")
    # Phase 9: no principal means an ANONYMOUS caller, which is refused for members-only projects; trusted in-process
    # components use the explicit infrastructure view (verified system principal named after the component)
    with pytest.raises(PermissionDenied, match="members-only"):
        orch.memory.retrieve(project_id=strict.id)
    assert [e.title for e in orch.memory.for_component("runtime").retrieve(project_id=strict.id)] == ["Plan"]
    other = orch.tasks.create_project("OtherMem")
    assert orch.memory.retrieve(project_id=other.id, principal=orch.people.operator, include_studio=False) == []


def test_markdown_import_goes_through_the_policy_door(orch, sandbox):
    proj = orch.tasks.create_project("Imp").id
    (sandbox.imports / "ok.md").write_text("fine")
    for who in (orch.agent_principal("narrative_designer"), orch.people.viewer):
        with pytest.raises(DENIED):
            orch.memory.import_markdown_file(sandbox.imports / "ok.md", MemoryScope.PROJECT, "game_design", "k", who,
                                             project_id=proj)
    assert audit_denied(orch, "filesystem.read")


# ---------------------------------------------------------------- agent execution + schedule
def test_agents_still_cannot_trigger_execution_and_denials_are_audited(orch):
    p = orch.tasks.create_project("Exec")
    t = orch.tasks.create_task(p.id, "T", acceptance_criteria=["x"], assignee_agent_id="game_designer")
    orch.tasks.submit(t.id)
    orch.tasks.refresh(p.id)
    d = orch.policy.evaluate("agent", "execute_task", principal=orch.agent_principal("game_designer"),
                             project_id=p.id, attrs={"agent_id": "game_designer"})
    assert not d.allowed and "agents cannot trigger" in d.reason
    with pytest.raises(DENIED):
        orch.scheduler.run(p.id, orch.agent_principal("game_designer"))
    assert orch.tasks.get_task(t.id).status != S.COMPLETED
