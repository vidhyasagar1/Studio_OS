"""OPT-IN live provider tests. They make REAL requests (the external ones are PAID, tiny: a few tokens) and therefore never run
unless a person sets STUDIOOS_LIVE_PROVIDER_TESTS=1 AND supplies the key and model for the provider in question. In every
other environment (CI, this repository's normal runs) they are skipped and no request is made.

    STUDIOOS_LIVE_PROVIDER_TESTS=1
    STUDIOOS_ANTHROPIC_API_KEY=...  STUDIOOS_LIVE_ANTHROPIC_MODEL=<model name>
    STUDIOOS_OPENAI_API_KEY=...     STUDIOOS_LIVE_OPENAI_MODEL=<model name>
    STUDIOOS_LIVE_LOCAL_ENDPOINT=http://127.0.0.1:<port>   STUDIOOS_LIVE_LOCAL_MODEL=<model name>

The live gate here is a test-only allow-gate: it stands in for a human's activation decision, which is why these tests must be
started on purpose. Keys are read from the process environment only and are never printed."""
import os

import pytest
from pydantic import SecretStr

from studioos.core.models import ExecutionStatus
from studioos.providers.anthropic_client import AnthropicProvider
from studioos.providers.base import ProviderRequest
from studioos.providers.local_model import LocalModelProvider
from studioos.providers.openai_client import OpenAIProvider

LIVE = os.environ.get("STUDIOOS_LIVE_PROVIDER_TESTS") == "1"
PROMPT = "Reply with the single word: ready"


class _TestOnlyGate:
    def authorize(self, request, provider):
        return {"provider": provider}

    def complete(self, ticket, result):
        pass


def _req(model):
    return ProviderRequest(task_id=1, agent_id="live_test", prompt=PROMPT, model=model, timeout_seconds=60,
                           metadata={"max_tokens": 16})


def _check(res, provider):
    assert res.status is ExecutionStatus.EXECUTED and res.ai_executed and res.provider == provider
    assert res.text.strip() and res.usage["input_tokens"] > 0 and res.usage["output_tokens"] > 0


@pytest.mark.skipif(not (LIVE and os.environ.get("STUDIOOS_ANTHROPIC_API_KEY") and os.environ.get("STUDIOOS_LIVE_ANTHROPIC_MODEL")),
                    reason="live Anthropic test is opt-in (paid): set STUDIOOS_LIVE_PROVIDER_TESTS=1, key and model")
def test_live_anthropic():
    p = AnthropicProvider(api_key=SecretStr(os.environ["STUDIOOS_ANTHROPIC_API_KEY"]), enabled_by_config=True, gate=_TestOnlyGate())
    _check(p.execute(_req(os.environ["STUDIOOS_LIVE_ANTHROPIC_MODEL"])), "anthropic")


@pytest.mark.skipif(not (LIVE and os.environ.get("STUDIOOS_OPENAI_API_KEY") and os.environ.get("STUDIOOS_LIVE_OPENAI_MODEL")),
                    reason="live OpenAI test is opt-in (paid): set STUDIOOS_LIVE_PROVIDER_TESTS=1, key and model")
def test_live_openai():
    p = OpenAIProvider(api_key=SecretStr(os.environ["STUDIOOS_OPENAI_API_KEY"]), enabled_by_config=True, gate=_TestOnlyGate())
    _check(p.execute(_req(os.environ["STUDIOOS_LIVE_OPENAI_MODEL"])), "openai")


@pytest.mark.skipif(not (LIVE and os.environ.get("STUDIOOS_LIVE_LOCAL_ENDPOINT") and os.environ.get("STUDIOOS_LIVE_LOCAL_MODEL")),
                    reason="live local-model test is opt-in: set STUDIOOS_LIVE_PROVIDER_TESTS=1, endpoint and model")
def test_live_local_model():
    p = LocalModelProvider(os.environ["STUDIOOS_LIVE_LOCAL_ENDPOINT"])
    assert p.status().value == "AVAILABLE"
    res = p.execute(_req(os.environ["STUDIOOS_LIVE_LOCAL_MODEL"]))
    assert res.status is ExecutionStatus.EXECUTED and res.text.strip()
