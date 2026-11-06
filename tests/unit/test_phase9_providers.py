"""Phase 9: AI provider readiness - interface, capabilities, health, retry policy, cost estimation, project-level permission,
failure handling. Everything here uses a mock provider; no real provider exists, nothing is activated, no network is used."""
import sqlite3
from decimal import Decimal

import pytest
from pydantic import SecretStr

from studioos.core.exceptions import (AuthenticationError, ConflictError, NotFoundError, PermissionDenied, ProviderDisabled,
                                      ProviderError, ValidationFailed)
from studioos.core.models import ActionCategory, ExecutionStatus, ProviderStatus
from studioos.providers.base import (AIProvider, ProviderCapabilities, ProviderRequest, ProviderResult, RetryPolicy,
                                     execute_with_retry)

DENIED = (PermissionDenied, AuthenticationError)
KEY = "sk" + "-" + "m" * 32          # built at runtime: no key-shaped literal in the repository


class MockProvider(AIProvider):
    """Scripted provider: each call pops the next outcome ('ok', 'timeout', 'fail', 'disabled')."""
    name = "mock"
    description = "test double"

    def __init__(self, script, external=False):
        self.script, self.calls, self.external = list(script), 0, external

    def execute(self, request):
        self.calls += 1
        step = self.script.pop(0)
        if step == "disabled":
            raise ProviderDisabled("mock is disabled")
        if step == "fail":
            raise ProviderError("mock failure")
        status = ExecutionStatus.TIMED_OUT if step == "timeout" else ExecutionStatus.EXECUTED
        return ProviderResult(provider=self.name, status=status, text="" if step == "timeout" else "done",
                              error="timed out" if step == "timeout" else "")

    def estimate_cost(self, request):
        return Decimal("0.02") * (len(request.prompt) // 100 + 1) if self.external else None


def ready_task(o, project, title="Draft"):
    """A task the scheduler could run: submitted and (via the agent preset) assigned."""
    task = o.tasks.create_task(project.id, title, acceptance_criteria=["x"], assignee_agent_id="game_designer",
                               actor=o.people.operator)
    o.tasks.submit(task.id, o.people.operator)
    o.tasks.refresh(project.id, o.people.operator)
    return o.tasks.for_component("test").get_task(task.id)


def req(idempotent=None):
    meta = {} if idempotent is None else {"idempotent": idempotent}
    return ProviderRequest(task_id=1, agent_id="game_designer", prompt="x" * 250, metadata=meta)


# ------------------------------------------------------------------ interface
def test_capabilities_health_and_cost_have_safe_defaults(orch):
    for name in ("deterministic", "claude_assisted", "external_api", "local_model"):
        prov = orch.providers.get(name)
        cap = prov.capabilities()
        assert isinstance(cap, ProviderCapabilities) and cap.sends_data_externally is bool(prov.external)
        assert cap.runs_locally is (not prov.external)
        health = prov.health_check()
        assert health["contacted_network"] is False and health["healthy"] is (prov.status() == ProviderStatus.AVAILABLE)
        assert prov.estimate_cost(req()) is None
    assert orch.providers.get("deterministic").status() == ProviderStatus.AVAILABLE
    assert orch.providers.get("external_api").status() != ProviderStatus.AVAILABLE


def test_mock_cost_estimation_is_decimal_and_local_providers_are_free():
    assert MockProvider(["ok"], external=True).estimate_cost(req()) == Decimal("0.06")
    assert MockProvider(["ok"]).estimate_cost(req()) is None


# ------------------------------------------------------------------ retry policy
def test_idempotent_requests_are_retried_after_a_timeout_up_to_the_bound():
    slept = []
    prov = MockProvider(["timeout", "timeout", "ok"])
    out = execute_with_retry(prov, req(idempotent=True), RetryPolicy(max_attempts=3, backoff_seconds=2), sleep=slept.append)
    assert out.status == ExecutionStatus.EXECUTED and out.usage["attempts"] == 3 and prov.calls == 3 and slept == [2, 4]
    prov = MockProvider(["timeout"] * 5)
    out = execute_with_retry(prov, req(idempotent=True), RetryPolicy(max_attempts=2), sleep=lambda s: None)
    assert out.status == ExecutionStatus.TIMED_OUT and prov.calls == 2 and out.usage["attempts"] == 2     # bounded


def test_an_uncertain_outcome_is_never_repeated_for_non_idempotent_requests():
    for meta in (None, False):
        prov = MockProvider(["timeout", "ok"])
        out = execute_with_retry(prov, req(idempotent=meta), RetryPolicy(max_attempts=3))
        assert out.status == ExecutionStatus.TIMED_OUT and prov.calls == 1 and out.usage["attempts"] == 1


def test_disabled_and_failed_providers_are_not_retried_and_the_policy_is_bounded():
    for step, exc in (("disabled", ProviderDisabled), ("fail", ProviderError)):
        prov = MockProvider([step, "ok"])
        with pytest.raises(exc):
            execute_with_retry(prov, req(idempotent=True), RetryPolicy(max_attempts=3))
        assert prov.calls == 1
    for bad in (0, 4, -1):
        with pytest.raises(ValueError):
            RetryPolicy(max_attempts=bad)
    with pytest.raises(ValueError):
        RetryPolicy(backoff_seconds=31)


# ------------------------------------------------------------------ provider failures through the execution adapter
def test_a_failing_provider_becomes_a_failed_execution_not_a_crash(orch):
    proj = orch.projects.create_project("Provider failure", "", orch.people.operator)
    task = ready_task(orch, proj)
    orch.providers.register(MockProvider(["fail"]))
    ex = orch.executions.schedule(task.id, "mock", orch.people.operator)
    done = orch.executions.run(ex.id, orch.identity.issue_system("scheduler"))
    assert done.status.value == "failed" and "mock failure" in done.error and done.ai_executed is False


# ------------------------------------------------------------------ project-level permission + activation gate
def test_external_providers_need_a_project_grant_and_the_grant_never_activates_anything(orch):
    pa = orch.provider_activation
    p = orch.projects.create_project("Grants", "", orch.people.operator)
    other = orch.projects.create_project("Elsewhere", "", orch.people.owner)
    assert pa.project_permitted("external_api", p.id) is False
    ready = pa.readiness("external_api", p.id)
    assert any(c["check"] == "project-level provider permission" and not c["ok"] for c in ready["checks"])
    for who in (orch.people.viewer, orch.people.approver, orch.agent_principal("game_designer"), "Vidhya", None):
        with pytest.raises(DENIED):
            pa.grant_project_permission("external_api", p.id, who, "please")
    with pytest.raises(ValidationFailed):
        pa.grant_project_permission("external_api", p.id, orch.people.operator, "  ")
    pa.grant_project_permission("external_api", p.id, orch.people.operator, "drafts need an assistant")
    assert pa.project_permitted("external_api", p.id) and not pa.project_permitted("external_api", other.id)
    with pytest.raises(ConflictError):
        pa.grant_project_permission("external_api", p.id, orch.people.operator, "again")
    with pytest.raises(DENIED):
        pa.revoke_project_permission("external_api", p.id, orch.people.owner, "owner is not a member of this project")
    with pytest.raises(DENIED):                                                        # studio ownership is not project rights
        pa.activate("external_api", p.id, orch.people.owner, 1, 2)
    orch.access.add_member(p.id, orch.people.owner.id, "admin", orch.people.operator)
    with pytest.raises(PermissionDenied, match="client implemented"):                  # the gate still refuses
        pa.activate("external_api", p.id, orch.people.owner, 1, 2)
    assert orch.providers.get("external_api").status() != ProviderStatus.AVAILABLE
    assert [g["provider"] for g in pa.project_permissions(p.id, orch.people.operator)] == ["external_api"]
    pa.revoke_project_permission("external_api", p.id, orch.people.operator, "no longer needed")
    assert pa.project_permitted("external_api", p.id) is False
    with pytest.raises(NotFoundError):
        pa.revoke_project_permission("external_api", p.id, orch.people.operator, "twice")
    pa.grant_project_permission("external_api", p.id, orch.people.operator, "granted again")        # history keeps both rows
    assert len(pa.project_permissions(p.id, orch.people.operator)) == 2


def test_a_registered_external_provider_is_refused_without_the_grant_and_even_with_it(orch):
    p = orch.projects.create_project("Gate", "", orch.people.operator)
    task = ready_task(orch, p)

    class Ext(MockProvider):
        name = "mock_external"

    ext = Ext(["ok", "ok"], external=True)
    orch.providers.register(ext)
    system = orch.identity.issue_system("scheduler")
    ex = orch.executions.schedule(task.id, "mock_external", orch.people.operator)
    refused = orch.executions.run(ex.id, system)
    assert refused.status.value == "failed" and "not permitted for this project" in refused.error and ext.calls == 0
    orch.provider_activation.grant_project_permission("mock_external", p.id, orch.people.operator, "test")
    ex2 = orch.executions.schedule(task.id, "mock_external", orch.people.operator)
    still = orch.executions.run(ex2.id, system)
    assert still.status.value == "failed" and "external_api_activation" in still.error and ext.calls == 0     # activation still needed


def test_permission_rows_are_append_only_and_audited(orch):
    pa = orch.provider_activation
    p = orch.projects.create_project("Rows", "", orch.people.operator)
    pa.grant_project_permission("external_api", p.id, orch.people.operator, "audit me")
    c = orch.conn
    for sql in ("DELETE FROM project_provider_permissions", "UPDATE project_provider_permissions SET provider='x'",
                "UPDATE project_provider_permissions SET granted_by='mallory'"):
        with pytest.raises(sqlite3.DatabaseError):
            c.execute(sql)
    pa.revoke_project_permission("external_api", p.id, orch.people.operator, "done")
    with pytest.raises(sqlite3.DatabaseError, match="revoked permission cannot change"):
        c.execute("UPDATE project_provider_permissions SET revoked_at=NULL")
    actions = [e.action for e in orch.audit.query(project_id=p.id) if e.action.startswith("provider.")]
    assert "provider.project_granted" in actions and "provider.project_revoked" in actions


def test_readiness_and_provider_listings_never_expose_a_secret(orch):
    orch.settings.anthropic_api_key = SecretStr(KEY)
    orch.settings.external_api_enabled = True
    p = orch.projects.create_project("Secrets", "", orch.people.operator)
    dump = repr([orch.provider_activation.readiness("external_api", p.id), orch.providers.list(),
                 [orch.providers.get(n).health_check() for n in ("external_api", "local_model")],
                 [orch.providers.get(n).capabilities() for n in ("external_api", "local_model")]])
    assert KEY not in dump and KEY[3:14] not in dump
