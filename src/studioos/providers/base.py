"""Provider-independent execution interface.

Distinguish clearly (see ExecutionRecord):  agent registered / task scheduled / task executed /
AI execution completed / result verified.  Only a provider that really ran a model may set
ai_executed=True; Phase 1 has none that does automatically.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional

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
