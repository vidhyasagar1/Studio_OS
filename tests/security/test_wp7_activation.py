"""WP7: real clients behind the owner-approved activation, project grant, call budget, expiry and audit. All traffic goes to a LOCAL
mock server on 127.0.0.1; keys are throwaway strings. Nothing paid, nothing external."""
import json
import threading

import pytest
from pydantic import SecretStr

from studioos.core.exceptions import ApprovalRequired, AuthenticationError, PermissionDenied, ProviderError, ValidationFailed
from studioos.core.models import ActionCategory as AC, ExecutionStatus
from studioos.providers.anthropic_client import AnthropicProvider
from studioos.providers.base import ProviderRequest
from studioos.providers.local_model import LocalModelProvider
from tests.security.mock_llm_server import MockLLM
from tests.unit.test_phase9_providers import ready_task

DENIED = (PermissionDenied, AuthenticationError)
KEY = "test-" + "k" * 24 + "-not-real"
PROMPT_MARK = "PRIVATE-DESIGN-DOC-MARKER"


@pytest.fixture
def srv():
    with MockLLM() as s:
        yield s


@pytest.fixture
def world(orch, srv):
    """Project with an approved budget, an Anthropic provider pointed at the mock, config switched on, gate wired."""
    o = orch
    o.settings.external_api_enabled = True
    o.settings.anthropic_api_key = SecretStr(KEY)
    sub = type("AnthropicLocal", (AnthropicProvider,), {"allow_loopback": True})
    prov = sub(base_url=srv.url, api_key=SecretStr(KEY), enabled_by_config=True, default_model="test-model",
               gate=o.provider_activation)
    o.providers.register(prov)
    p = o.projects.create_project("Real provider game", "", o.people.operator)
    o.access.add_member(p.id, o.people.owner.id, "admin", o.people.operator)
    o.access.add_member(p.id, "Alice Approver", "reviewer", o.people.operator)
    o.budget.set_approved_budget(p.id, 500, o.people.approver)
    task = ready_task(o, p)
    return o, p, task, prov


def approvals(o, p, decide=True):
    out = o.provider_activation.request_activation("anthropic", p.id, o.people.operator, "drafting help for design docs")
    if decide:
        for aid in out.values():
            o.approvals.decide(aid, True, o.people.owner, "ok")
    return out["activation_approval_id"], out["data_transfer_approval_id"]


def activate(o, p, **kw):
    a, b = approvals(o, p)
    o.provider_activation.grant_project_permission("anthropic", p.id, o.people.operator, "needed for drafts")
    return o.provider_activation.activate("anthropic", p.id, o.people.owner, a, b, **kw)


def run(o, task):
    """Schedule and run one execution through the real adapter as the scheduler component."""
    rec = o.executions.schedule(task.id, "anthropic", o.people.operator)
    return o.executions.run(rec.id, o.identity.issue_system("scheduler"))


def whole_database_text(o):
    c = o.conn
    out = []
    for (name,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        for row in c.execute(f"SELECT * FROM {name}"):
            out.append(repr(tuple(row)))
    return "\n".join(out)


# ------------------------------------------------------------------ nothing is sent without a complete, current authorization
def test_a_configured_keyed_and_granted_provider_still_sends_nothing_without_an_activation(world, srv):
    o, p, task, prov = world
    o.provider_activation.grant_project_permission("anthropic", p.id, o.people.operator, "needed")
    rec = run(o, task)
    assert rec.status is ExecutionStatus.FAILED and "external_api_activation" in rec.error
    assert srv.requests == []


def test_a_full_activation_lets_exactly_the_budgeted_calls_through_and_audits_them(world, srv):
    o, p, task, prov = world
    act = activate(o, p, max_calls=2, hours=1)
    assert act["calls_used"] == 0 and act["max_calls"] == 2 and act["activated_by"] == "Vidhya"
    first = run(o, task)
    assert first.status is ExecutionStatus.EXECUTED and first.ai_executed and first.output == "Hello from the mock."
    assert first.usage["input_tokens"] == 11 and first.usage["output_tokens"] == 7
    run(o, task)
    third = run(o, task)
    assert third.status is ExecutionStatus.FAILED and "external_api_activation" in third.error             # the policy stops it before the gate is reached
    assert len(srv.requests) == 2                                                      # the third never left the process
    assert o.provider_activation.activation(act["id"])["calls_used"] == 2
    kinds = [a.action for a in o.audit.query(action_prefix="provider.call", limit=100)]
    assert kinds.count("provider.call_authorized") == 2 and kinds.count("provider.call_completed") == 2
    assert sum(r["quantity"] for r in o.budget.usage_records(p.id) if r["kind"] == "provider:anthropic:calls") == 2.0
    assert sum(r["quantity"] for r in o.budget.usage_records(p.id) if r["kind"] == "provider:anthropic:tokens") == 36.0
    assert o.audit.verify_integrity()["ok"]


def test_the_activation_consumes_both_approvals_and_cannot_be_repeated_with_them(world):
    o, p, task, prov = world
    a, b = approvals(o, p)
    o.provider_activation.grant_project_permission("anthropic", p.id, o.people.operator, "needed")
    o.provider_activation.activate("anthropic", p.id, o.people.owner, a, b)
    assert o.approvals.get(a).consumed and o.approvals.get(b).consumed
    with pytest.raises(ApprovalRequired, match="already used"):
        o.provider_activation.activate("anthropic", p.id, o.people.owner, a, b)
    assert len([r for r in o.conn.execute("SELECT id FROM provider_activations")]) == 1       # the retry added nothing


def test_prompts_keys_and_answers_never_reach_the_audit_log_usage_rows_or_any_table_but_the_execution_record(world, srv):
    o, p, task, prov = world
    activate(o, p)
    rec = run(o, task)
    assert rec.status is ExecutionStatus.EXECUTED
    assert srv.requests[0]["headers"]["x-api-key"] == KEY                             # the key was used for the request ...
    dump = whole_database_text(o)
    assert KEY not in dump and KEY not in repr(o.settings) and KEY not in json.dumps(o.settings.public_dict())
    audit_text = json.dumps([(a.action, a.details) for a in o.audit.query(limit=5000)], default=str)
    assert KEY not in audit_text and "k" * 24 not in audit_text
    for r in o.audit.query(action_prefix="provider.call_authorized"):
        assert set(r.details) >= {"prompt_chars", "prompt_sha256_prefix"} and "prompt" not in r.details
    assert "Hello from the mock." not in audit_text                                      # the answer lives only in the execution


# ------------------------------------------------------------------ every precondition is enforced on every call
def test_revocation_stops_the_very_next_call(world, srv):
    o, p, task, prov = world
    act = activate(o, p)
    assert run(o, task).status is ExecutionStatus.EXECUTED
    o.provider_activation.revoke_activation(act["id"], o.people.operator, "stop for now")
    refused = run(o, task)
    assert refused.status is ExecutionStatus.FAILED and len(srv.requests) == 1
    with pytest.raises(ValidationFailed):
        o.provider_activation.revoke_activation(act["id"], o.people.operator, " ")
    with pytest.raises(Exception, match="already revoked"):
        o.provider_activation.revoke_activation(act["id"], o.people.operator, "twice")


def test_an_expired_activation_sends_nothing(world, srv, monkeypatch):
    o, p, task, prov = world
    activate(o, p, hours=1)
    later = "2999-01-01T00:00:00+00:00"
    monkeypatch.setattr("studioos.providers.activation.utcnow_iso", lambda: later)
    monkeypatch.setattr("studioos.core.database.utcnow_iso", lambda: later)
    rec = run(o, task)
    assert rec.status is ExecutionStatus.FAILED and srv.requests == []


def test_switching_external_apis_off_or_revoking_the_project_grant_stops_calls(world, srv):
    o, p, task, prov = world
    activate(o, p, max_calls=10)
    o.settings.external_api_enabled = False
    prov._enabled_by_config = False                                                   # what a restart with the flag off does
    assert run(o, task).status is ExecutionStatus.FAILED and srv.requests == []
    prov._enabled_by_config = True
    o.provider_activation.revoke_project_permission("anthropic", p.id, o.people.operator, "no longer allowed")
    assert run(o, task).status is ExecutionStatus.FAILED and srv.requests == []


def test_without_budget_headroom_nothing_is_sent(world, srv):
    o, p, task, prov = world
    activate(o, p)
    other = o.projects.create_project("No budget", "", o.people.operator)
    t2 = ready_task(o, other)
    o.provider_activation.grant_project_permission("anthropic", other.id, o.people.operator, "x")
    rec = o.executions.run(o.executions.schedule(t2.id, "anthropic", o.people.operator).id, o.identity.issue_system("scheduler"))
    assert rec.status is ExecutionStatus.FAILED and srv.requests == []


def test_an_activation_for_one_project_never_covers_another(world, srv):
    o, p, task, prov = world
    activate(o, p)
    other = o.projects.create_project("Other game", "", o.people.operator)
    o.access.add_member(other.id, "Alice Approver", "reviewer", o.people.operator)
    o.budget.set_approved_budget(other.id, 100, o.people.approver)
    o.provider_activation.grant_project_permission("anthropic", other.id, o.people.operator, "granted but not activated")
    t2 = ready_task(o, other)
    rec = o.executions.run(o.executions.schedule(t2.id, "anthropic", o.people.operator).id, o.identity.issue_system("scheduler"))
    assert rec.status is ExecutionStatus.FAILED and "external_api_activation" in rec.error and srv.requests == []


def test_the_call_budget_holds_under_concurrency(world, srv):
    o, p, task, prov = world
    activate(o, p, max_calls=3)
    results = []

    def attempt():
        try:
            o.provider_activation.authorize(ProviderRequest(task_id=task.id, agent_id="game_designer", prompt="p"), "anthropic")
            results.append("ok")
        except ProviderError:
            results.append("refused")
    threads = [threading.Thread(target=attempt) for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("ok") == 3 and results.count("refused") == 7


# ------------------------------------------------------------------ who may activate
def test_only_an_owner_who_administers_the_project_can_activate_and_nobody_can_activate_placeholders(world):
    o, p, task, prov = world
    a, b = approvals(o, p)
    o.provider_activation.grant_project_permission("anthropic", p.id, o.people.operator, "needed")
    for who in (o.people.operator, o.people.approver, o.people.viewer, o.agent_principal("game_designer"), "Vidhya", None,
                o.identity.issue_system("scheduler")):
        with pytest.raises(DENIED):
            o.provider_activation.activate("anthropic", p.id, who, a, b)
    assert o.approvals.is_valid_gate(a, AC.EXTERNAL_API_ACTIVATION)                         # refusals consumed nothing
    for name in ("external_api", "local_model"):
        with pytest.raises(PermissionDenied):
            o.provider_activation.activate(name, p.id, o.people.owner, a, b)
    for bad in ({"max_calls": 0}, {"max_calls": 1001}, {"max_calls": True}, {"hours": 0}, {"hours": 25}, {"hours": True}):
        with pytest.raises(ValidationFailed):
            o.provider_activation.activate("anthropic", p.id, o.people.owner, a, b, **bad)
    assert o.approvals.is_valid_gate(a, AC.EXTERNAL_API_ACTIVATION)


def test_pending_or_missing_approvals_block_activation(world):
    o, p, task, prov = world
    a, b = approvals(o, p, decide=False)
    o.provider_activation.grant_project_permission("anthropic", p.id, o.people.operator, "needed")
    with pytest.raises(PermissionDenied, match="activation approval"):
        o.provider_activation.activate("anthropic", p.id, o.people.owner, a, b)
    with pytest.raises(PermissionDenied):
        o.provider_activation.activate("anthropic", p.id, o.people.owner, 9999, 9998)


def test_activation_rows_are_append_only(world):
    o, p, task, prov = world
    act = activate(o, p)
    import sqlite3
    for sql in ("UPDATE provider_activations SET max_calls=1000", "UPDATE provider_activations SET expires_at='2999-01-01T00:00:00+00:00'",
                "DELETE FROM provider_activations"):
        with pytest.raises(sqlite3.DatabaseError):
            o.conn.execute(sql)
    o.conn.execute("UPDATE provider_activations SET calls_used=1 WHERE id=?", (act["id"],))
    with pytest.raises(sqlite3.DatabaseError, match="cannot go back"):
        o.conn.execute("UPDATE provider_activations SET calls_used=0 WHERE id=?", (act["id"],))
    with pytest.raises(sqlite3.DatabaseError):
        o.conn.execute("UPDATE provider_activations SET calls_used=99 WHERE id=?", (act["id"],))     # beyond max_calls


# ------------------------------------------------------------------ defaults
def test_every_real_provider_is_off_by_default_and_the_default_registry_cannot_reach_the_network(orch):
    for name in ("anthropic", "openai"):
        prov = orch.providers.get(name)
        assert prov.status().value == "DISABLED" and prov.external is True and prov.gate is orch.provider_activation
        assert prov.describe()["key"] == "not set"
    assert orch.providers.get("local_model").status().value == "NOT_CONFIGURED"
    assert orch.providers.get("anthropic").base_url == "https://api.anthropic.com"
    assert orch.providers.get("openai").base_url == "https://api.openai.com"


# ------------------------------------------------------------------ local model
def test_the_local_model_runs_on_loopback_without_a_key_or_an_activation(orch, srv):
    srv.handler = MockLLM.openai_ok
    local = LocalModelProvider(srv.url, default_model="llama-test")
    orch.providers.register(local)
    assert local.status().value == "AVAILABLE" and local.external is False
    p = orch.projects.create_project("Local game", "", orch.people.operator)
    task = ready_task(orch, p)
    rec = orch.executions.run(orch.executions.schedule(task.id, "local_model", orch.people.operator).id,
                              orch.identity.issue_system("scheduler"))
    assert rec.status is ExecutionStatus.EXECUTED and rec.output == "Hi from the mock." and rec.usage["input_tokens"] == 5
    r = srv.requests[0]
    assert r["path"] == "/v1/chat/completions" and "authorization" not in r["headers"] and "x-api-key" not in r["headers"]
    assert r["body"]["model"] == "llama-test" and r["body"]["stream"] is False


@pytest.mark.parametrize("endpoint", ["http://192.168.1.20:11434", "https://api.openai.com", "http://example.com", "http://user:pw@localhost:1"])
def test_a_local_endpoint_that_is_not_loopback_is_refused_and_nothing_is_sent(endpoint):
    local = LocalModelProvider(endpoint, default_model="m")
    assert local.status().value == "NOT_CONFIGURED" and "loopback" in local.status_reason()
    with pytest.raises(Exception):
        local.execute(ProviderRequest(task_id=1, agent_id="a", prompt="p"))
