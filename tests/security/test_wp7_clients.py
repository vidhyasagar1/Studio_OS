"""WP7 (clients): Anthropic / OpenAI / local-model HTTP clients against a LOCAL MOCK server. No real service is contacted.
Keys here are throwaway strings that exist only in test memory."""
import json

import pytest
from pydantic import SecretStr

from studioos.core.exceptions import ProviderDisabled, ProviderError
from studioos.core.models import ExecutionStatus, ProviderStatus
from studioos.providers.anthropic_client import AnthropicProvider
from studioos.providers.base import ProviderRequest, execute_with_retry, RetryPolicy
from studioos.providers.http_chat import MAX_RESPONSE_BYTES, ExternalHttpProvider, scrub, validate_base_url
from studioos.providers.openai_client import OpenAIProvider
from tests.security.mock_llm_server import MockLLM

KEY = SecretStr("test-key-not-real-0123456789")


class Gate:
    """A recording CallGate."""
    def __init__(self, refuse=None):
        self.refuse, self.authorized, self.completed = refuse, [], []

    def authorize(self, request, provider):
        if self.refuse:
            raise ProviderError(self.refuse)
        self.authorized.append((provider, request.task_id))
        return {"n": len(self.authorized)}

    def complete(self, ticket, result):
        self.completed.append((ticket, result.status, result.usage))


def req(prompt="Write a haiku about doors.", **kw):
    return ProviderRequest(task_id=1, agent_id="game_designer", prompt=prompt, model=kw.pop("model", "test-model"), **kw)


def anthropic(url, gate=None, **kw):
    kw.setdefault("enabled_by_config", True)
    kw.setdefault("api_key", KEY)
    return _allow_local(AnthropicProvider, url, gate, **kw)


def openai(url, gate=None, **kw):
    kw.setdefault("enabled_by_config", True)
    kw.setdefault("api_key", KEY)
    return _allow_local(OpenAIProvider, url, gate, **kw)


def _allow_local(cls, url, gate, **kw):
    """The production classes only accept their official https host; tests point a subclass at the loopback mock."""
    sub = type(cls.__name__ + "Local", (cls,), {"allow_loopback": True})
    return sub(base_url=url, gate=gate, **kw)


# ------------------------------------------------------------------ base URL validation (the key can only go to two places)
@pytest.mark.parametrize("url", ["https://evil.example.com", "http://api.anthropic.com", "https://api.anthropic.com:8443",
                                 "https://api.anthropic.com.evil.com", "https://user:pw@api.anthropic.com", "https://api.anthropic.com?x=1",
                                 "ftp://api.anthropic.com", "http://127.0.0.1:9", "https://api.openai.com", "", None, "//api.anthropic.com"])
def test_the_anthropic_provider_refuses_any_host_but_its_own(url):
    with pytest.raises(ProviderError):
        AnthropicProvider(base_url=url, api_key=KEY)


def test_the_official_hosts_are_accepted_and_nothing_else_is_configurable():
    assert AnthropicProvider(api_key=KEY).base_url == "https://api.anthropic.com"
    assert OpenAIProvider(api_key=KEY).base_url == "https://api.openai.com"
    with pytest.raises(ProviderError):
        OpenAIProvider(base_url="https://api.anthropic.com", api_key=KEY)
    assert validate_base_url("http://localhost:11434/", official_host=None, allow_loopback=True) == "http://localhost:11434"
    with pytest.raises(ProviderError):
        validate_base_url("http://192.168.1.5:11434", official_host=None, allow_loopback=True)
    with pytest.raises(ProviderError):
        validate_base_url("http://localhost:11434", official_host=None, allow_loopback=False)


# ------------------------------------------------------------------ disabled by default; fail closed
def test_a_default_external_provider_is_disabled_makes_no_request_and_needs_a_gate():
    with MockLLM() as srv:
        p = anthropic(srv.url, Gate(), enabled_by_config=False)
        assert p.status() is ProviderStatus.DISABLED and "STUDIOOS_EXTERNAL_API_ENABLED" in p.status_reason()
        with pytest.raises(ProviderDisabled):
            p.execute(req())
        nokey = anthropic(srv.url, Gate(), api_key=None)
        assert nokey.status() is ProviderStatus.NOT_CONFIGURED
        with pytest.raises(ProviderDisabled):
            nokey.execute(req())
        ungated = anthropic(srv.url, None)                                   # configured and keyed but nothing authorizes calls
        assert ungated.status() is ProviderStatus.AVAILABLE
        with pytest.raises(ProviderDisabled, match="no call authorization"):
            ungated.execute(req())
        assert srv.requests == []                                            # not a single request left the process


def test_a_refusing_gate_stops_the_request_before_the_network():
    with MockLLM() as srv:
        p = anthropic(srv.url, Gate(refuse="no active activation for this project"))
        with pytest.raises(ProviderError, match="no active activation"):
            p.execute(req())
        assert srv.requests == []


def test_describe_never_reveals_the_key():
    p = AnthropicProvider(api_key=KEY, enabled_by_config=True)
    blob = json.dumps(p.describe()) + repr(p.__dict__.get("_key")) + p.status_reason()
    assert "test-key-not-real" not in blob and p.describe()["key"] == "set"
    assert AnthropicProvider().describe()["key"] == "not set"


# ------------------------------------------------------------------ Anthropic request/response
def test_anthropic_request_shape_headers_and_parsing():
    with MockLLM() as srv:
        gate = Gate()
        p = anthropic(srv.url, gate)
        res = p.execute(req(metadata={"acceptance_criteria": ["secret criteria"], "max_tokens": 50}))
        r = srv.requests[0]
        assert r["path"] == "/v1/messages" and r["headers"]["x-api-key"] == KEY.get_secret_value()
        assert r["headers"]["anthropic-version"] == "2023-06-01" and r["headers"]["content-type"] == "application/json"
        assert r["body"] == {"model": "test-model", "max_tokens": 50, "messages": [{"role": "user", "content": "Write a haiku about doors."}]}
        assert b"secret criteria" not in r["raw"] and b"game_designer" not in r["raw"]       # only the prompt is sent
        assert res.status is ExecutionStatus.EXECUTED and res.ai_executed and res.text == "Hello from the mock."
        assert res.usage["input_tokens"] == 11 and res.usage["output_tokens"] == 7 and res.provider == "anthropic"
        assert gate.authorized == [("anthropic", 1)] and gate.completed[0][1] is ExecutionStatus.EXECUTED


def test_max_tokens_is_bounded_and_a_missing_model_is_refused_locally():
    with MockLLM() as srv:
        p = anthropic(srv.url, Gate(), max_output_tokens=10_000_000)
        p.execute(req(metadata={"max_tokens": 10**9}))
        assert srv.requests[0]["body"]["max_tokens"] == 8192
        p.execute(req(metadata={"max_tokens": True}))
        assert srv.requests[1]["body"]["max_tokens"] == 8192                 # bool is not a number
        before = len(srv.requests)
        for model in ("", "unconfigured"):
            with pytest.raises(ProviderError, match="no model"):
                anthropic(srv.url, Gate()).execute(req(model=model))
        with pytest.raises(ProviderError, match="invalid model"):
            anthropic(srv.url, Gate()).execute(req(model="m; rm -rf"))
        assert len(srv.requests) == before


@pytest.mark.parametrize("prompt", ["", "   ", "x" * 200_001])
def test_empty_or_oversized_prompts_never_reach_the_gate_or_network(prompt):
    with MockLLM() as srv:
        gate = Gate()
        with pytest.raises(ProviderError):
            anthropic(srv.url, gate).execute(req(prompt=prompt))
        assert srv.requests == [] and gate.authorized == []


# ------------------------------------------------------------------ OpenAI
def test_openai_request_shape_headers_and_parsing():
    with MockLLM() as srv:
        srv.handler = MockLLM.openai_ok
        res = openai(srv.url, Gate()).execute(req(model="gpt-test"))
        r = srv.requests[0]
        assert r["path"] == "/v1/chat/completions" and r["headers"]["authorization"] == f"Bearer {KEY.get_secret_value()}"
        assert r["body"]["model"] == "gpt-test" and r["body"]["messages"] == [{"role": "user", "content": "Write a haiku about doors."}]
        assert r["body"]["max_completion_tokens"] == 1024
        assert res.text == "Hi from the mock." and res.usage["input_tokens"] == 5 and res.usage["output_tokens"] == 3 and res.ai_executed


# ------------------------------------------------------------------ failures are honest
@pytest.mark.parametrize("status,match", [(401, "authentication was refused"), (403, "authentication was refused"),
                                          (429, "rate limited"), (500, "HTTP 500"), (400, "HTTP 400")])
def test_http_errors_are_reported_without_leaking_the_key(status, match):
    with MockLLM() as srv:
        srv.handler = MockLLM.fixed(status, {"error": {"message": f"bad request, your key {KEY.get_secret_value()} is wrong"}})
        gate = Gate()
        with pytest.raises(ProviderError, match=match) as e:
            anthropic(srv.url, gate).execute(req())
        assert KEY.get_secret_value() not in str(e.value) and "test-key-not-real" not in str(e.value)
        assert gate.completed[0][1] is ExecutionStatus.FAILED                 # the call was accounted as a failure


@pytest.mark.parametrize("raw", [b"not json at all", b"[]", b"{}", json.dumps({"content": []}).encode(),
                                 json.dumps({"content": [{"type": "tool_use"}]}).encode()])
def test_malformed_or_empty_responses_are_errors_not_successes(raw):
    with MockLLM() as srv:
        srv.handler = MockLLM.fixed(200, raw=raw)
        with pytest.raises(ProviderError):
            anthropic(srv.url, Gate()).execute(req())


def test_an_oversized_response_is_discarded():
    with MockLLM() as srv:
        srv.handler = MockLLM.fixed(200, raw=b'{"content":"' + b"a" * (MAX_RESPONSE_BYTES + 10) + b'"}')
        with pytest.raises(ProviderError, match="larger than"):
            anthropic(srv.url, Gate()).execute(req())


def test_a_redirect_is_refused_and_the_key_is_not_forwarded():
    with MockLLM() as target, MockLLM() as origin:
        origin.handler = MockLLM.fixed(307, {}, headers={"Location": target.url + "/v1/messages"})
        with pytest.raises(ProviderError, match="redirect was refused"):
            anthropic(origin.url, Gate()).execute(req())
        assert target.requests == [] and len(origin.requests) == 1


def test_a_timeout_is_reported_as_uncertain_and_never_retried_unless_idempotent():
    with MockLLM() as srv:
        srv.handler = MockLLM.slow(1.5)
        gate = Gate()
        p = anthropic(srv.url, gate)
        res = p.execute(req(timeout_seconds=0.3))
        assert res.status is ExecutionStatus.TIMED_OUT and not res.ai_executed and "uncertain" in res.usage["outcome"]
        out = execute_with_retry(p, req(timeout_seconds=0.3), RetryPolicy(max_attempts=3))          # non-idempotent: one attempt
        assert out.usage["attempts"] == 1
        n = len(srv.requests)
        both = execute_with_retry(p, req(timeout_seconds=0.3, metadata={"idempotent": True}), RetryPolicy(max_attempts=2))
        assert both.usage["attempts"] == 2 and len(srv.requests) == n + 2


def test_connection_failures_name_the_host_but_never_the_key():
    p = anthropic("http://127.0.0.1:9", Gate())                           # nothing listens on port 9
    with pytest.raises(ProviderError, match="could not connect") as e:
        p.execute(req(timeout_seconds=2))
    assert "test-key-not-real" not in str(e.value)


def test_scrub_removes_secrets_from_any_text():
    assert scrub("x TOPSECRET123 y", SecretStr("TOPSECRET123")) == "x [REDACTED-SECRET] y"
    assert scrub("ok", None) == "ok"


def test_the_external_base_class_cannot_be_used_without_a_host():
    class Bare(ExternalHttpProvider):
        name = "bare"
        official_host = None
        path = "/x"
        _headers = _body = _parse = lambda *a, **k: {}
    with pytest.raises(ProviderError):
        Bare(api_key=KEY)
