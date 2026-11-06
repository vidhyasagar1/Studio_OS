"""Local model provider: an interface slot only. No local model runtime is implemented or bundled."""
from __future__ import annotations

from typing import Optional

from ..core.exceptions import ProviderDisabled
from ..core.models import ProviderStatus
from .base import AIProvider, ProviderRequest, ProviderResult


class LocalModelProvider(AIProvider):
    name = "local_model"
    description = "Placeholder for a locally hosted model. Not implemented; reported honestly as unavailable."

    def __init__(self, endpoint: Optional[str] = None):
        self._endpoint = endpoint

    @property
    def enabled(self) -> bool:  # type: ignore[override]
        return False

    def status(self) -> ProviderStatus:
        return ProviderStatus.DISABLED if self._endpoint else ProviderStatus.NOT_CONFIGURED

    def status_reason(self) -> str:
        return ("an endpoint is configured but no local-model client is implemented" if self._endpoint
                else "no local model endpoint configured (STUDIOOS_LOCAL_MODEL_ENDPOINT)")

    def execute(self, request: ProviderRequest) -> ProviderResult:
        raise ProviderDisabled(f"local_model is {self.status().value}: {self.status_reason()}")
