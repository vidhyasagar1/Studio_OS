"""Provider-independent execution interface.

Distinguish clearly (see ExecutionRecord):  agent registered / task scheduled / task executed /
AI execution completed / result verified.  Only a provider that really ran a model may set
ai_executed=True; Phase 1 has none that does automatically.
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Any, Callable, Optional

from pydantic import BaseModel, Field

from ..core.exceptions import ProviderError
from ..core.models import ExecutionStatus, ProviderStatus


class ProviderRequest(BaseModel):
    task_id: int
    agent_id: str
    prompt: str
    model: str = ""
    timeout_seconds: float = Field(default=30.0, gt=0, le=3600)
    handler: Optional[str] = None                     # deterministic provider: handler name
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProviderResult(BaseModel):
    provider: str
    model: str = ""
    status: ExecutionStatus
    ai_executed: bool = False
    text: str = ""
    error: str = ""
    usage: dict[str, Any] = Field(default_factory=dict)   # tokens/cost metadata when available
    duration_ms: int = 0


class ProviderCapabilities(BaseModel):
    """What a provider declares about itself (never a claim about the quality of its output)."""
    runs_locally: bool = True
    sends_data_externally: bool = False
    supports_streaming: bool = False
    supports_tools: bool = False
    deterministic: bool = False
    max_context_tokens: Optional[int] = None
    models: list[str] = Field(default_factory=list)


class RetryPolicy(BaseModel):
    """Bounded retries. Only requests the caller marked `metadata["idempotent"] = True` are retried, and only after a timeout:
    after a timeout the outcome is uncertain, so a non-idempotent request is NEVER repeated automatically."""
    max_attempts: int = Field(default=1, ge=1, le=3)
    backoff_seconds: float = Field(default=0.0, ge=0, le=30)


class AIProvider(ABC):
    external = False        # True = sends data outside this machine; needs an approved activation
    name: str = "abstract"
    description: str = ""
    enabled: bool = True

    @abstractmethod
    def execute(self, request: ProviderRequest) -> ProviderResult:
        """Run the request. Raise ProviderError subclasses for failures."""

    def status(self) -> ProviderStatus:
        """AVAILABLE / DISABLED / NOT_CONFIGURED / ERROR. Never claim AVAILABLE for something that cannot run."""
        return ProviderStatus.AVAILABLE if self.enabled else ProviderStatus.DISABLED

    def status_reason(self) -> str:
        return ""

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(runs_locally=not self.external, sends_data_externally=bool(self.external))

    def health_check(self) -> dict[str, Any]:
        """Local, side-effect-free health report derived from status(); it never contacts a network service."""
        st = self.status()
        return {"provider": self.name, "healthy": st == ProviderStatus.AVAILABLE, "status": st.value,
                "detail": self.status_reason() or st.value, "contacted_network": False}

    def estimate_cost(self, request: "ProviderRequest") -> Optional[Decimal]:
        """Estimated cost of a request in the studio currency, or None when the provider has no cost (local providers)."""
        return None

    def describe(self) -> dict[str, Any]:
        st = self.status()
        return {"name": self.name, "status": st.value, "enabled": st == ProviderStatus.AVAILABLE,
                "reason": self.status_reason(), "description": self.description}


class ProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, AIProvider] = {}

    def register(self, provider: AIProvider) -> AIProvider:
        self._providers[provider.name] = provider
        return provider

    def get(self, name: str) -> AIProvider:
        if name not in self._providers:
            raise ProviderError(f"unknown provider '{name}' (known: {sorted(self._providers)})")
        return self._providers[name]

    def list(self) -> list[dict[str, Any]]:
        return [p.describe() for p in self._providers.values()]


def execute_with_retry(provider: AIProvider, request: ProviderRequest, policy: Optional[RetryPolicy] = None,
                       sleep: Callable[[float], None] = time.sleep) -> ProviderResult:
    """Run a request under a bounded retry policy (see RetryPolicy). Failures that are not timeouts, disabled or refused
    providers and non-idempotent requests are returned after ONE attempt. `usage["attempts"]` records how many were made."""
    policy = policy or RetryPolicy()
    idempotent = request.metadata.get("idempotent") is True
    attempts = 0
    while True:
        attempts += 1
        result = provider.execute(request)                  # ProviderError (disabled/refused) propagates: never retried
        if result.status != ExecutionStatus.TIMED_OUT or not idempotent or attempts >= policy.max_attempts:
            return result.model_copy(update={"usage": {**result.usage, "attempts": attempts}})
        if policy.backoff_seconds:
            sleep(policy.backoff_seconds * attempts)
