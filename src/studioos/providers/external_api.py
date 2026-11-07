"""External AI API provider: present as an interface, DISABLED in Phase 1."""
from __future__ import annotations

from ..core.exceptions import ProviderDisabled
from ..core.models import ProviderStatus
from .base import AIProvider, ProviderRequest, ProviderResult


class ExternalApiProvider(AIProvider):
    external = True
    name = "external_api"
    description = "Disabled until credentials and written authorization exist. Not implemented in Phase 1."

    def __init__(self, enabled_by_config: bool = False, has_credentials: bool = False):
        self._enabled_by_config = enabled_by_config
        self._has_credentials = has_credentials

    @property
    def enabled(self) -> bool:  # type: ignore[override]
        return False  # even with config + key, no client exists yet

    def status(self) -> ProviderStatus:
        if not self._enabled_by_config:
            return ProviderStatus.DISABLED
        if not self._has_credentials:
            return ProviderStatus.NOT_CONFIGURED
        return ProviderStatus.DISABLED          # configured, but no client is implemented or authorized

    def status_reason(self) -> str:
        if not self._enabled_by_config:
            return "disabled by configuration (STUDIOOS_EXTERNAL_API_ENABLED=false)"
        if not self._has_credentials:
            return "enabled but no credentials configured"
        return "no external API client is implemented; activation also needs an approved external_api_activation"

    def execute(self, request: ProviderRequest) -> ProviderResult:
        if not self._enabled_by_config:
            raise ProviderDisabled("external API execution is disabled (STUDIOOS_EXTERNAL_API_ENABLED=false)")
        if not self._has_credentials:
            raise ProviderDisabled("external API enabled but no credentials configured")
        raise ProviderDisabled("external API execution is not implemented in Phase 1; "
                               "it also requires budget approval for API costs")
