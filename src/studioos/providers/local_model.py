"""Local model provider: an OpenAI-compatible chat endpoint on THIS machine (Ollama, LM Studio, llama.cpp server, vLLM ...).

Disabled until an operator sets STUDIOOS_LOCAL_MODEL_ENDPOINT. Only loopback addresses (127.0.0.1, localhost, ::1) are accepted, so
the prompt cannot leave the machine through this provider; a non-loopback endpoint is refused at construction and the provider then
reports itself as not configured. No key is used or needed. Because nothing is transmitted externally and nothing is paid, no
activation is required once the endpoint is configured (the normal task, agent and project-access rules still apply)."""
from __future__ import annotations

from typing import Any, Optional

from ..core.exceptions import ProviderError
from ..core.models import ProviderStatus
from .http_chat import HttpChatProvider
from .openai_client import parse_chat_completion


class LocalModelProvider(HttpChatProvider):
    name = "local_model"
    description = "A model served on this machine through an OpenAI-compatible endpoint. Disabled until an endpoint is configured."
    external = False
    allow_loopback = True
    path = "/v1/chat/completions"

    def __init__(self, endpoint: Optional[str] = None, *, default_model: str = "unconfigured", **kw: Any):
        self._endpoint = endpoint or None
        self._config_error = ""
        base = "http://127.0.0.1:1"                        # never used while unconfigured; keeps the base class valid
        if self._endpoint:
            try:
                super().__init__(base_url=self._endpoint, default_model=default_model, **kw)
                return
            except ProviderError as e:
                self._config_error = str(e)
        super().__init__(base_url=base, default_model=default_model, **kw)

    def status(self) -> ProviderStatus:
        if not self._endpoint or self._config_error:
            return ProviderStatus.NOT_CONFIGURED
        return ProviderStatus.AVAILABLE

    def status_reason(self) -> str:
        if not self._endpoint:
            return "no local model endpoint configured (STUDIOOS_LOCAL_MODEL_ENDPOINT)"
        if self._config_error:
            return f"the configured endpoint is not usable: {self._config_error} (STUDIOOS_LOCAL_MODEL_ENDPOINT must be a loopback URL)"
        return "a loopback endpoint is configured; requests stay on this machine"

    def _headers(self) -> dict[str, str]:
        return {}

    def _body(self, model: str, prompt: str, max_tokens: int) -> dict[str, Any]:
        return {"model": model, "max_tokens": max_tokens, "stream": False,
                "messages": [{"role": "user", "content": prompt}]}

    def _parse(self, data: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
        return parse_chat_completion(self.name, data)
