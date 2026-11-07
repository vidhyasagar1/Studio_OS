"""Anthropic Messages API client (HTTPS to api.anthropic.com only; see http_chat.py for the safety properties).

Authenticates with an Anthropic API key supplied by the operator in STUDIOOS_ANTHROPIC_API_KEY. It never reads Claude Code or any
other tool's credentials. Requests are paid by the key's owner: StudioOS limits them through activation, project grants, a per-
activation call limit and the project budget, and records usage (tokens, calls) but does not process payments."""
from __future__ import annotations

from typing import Any

from ..core.exceptions import ProviderError
from .http_chat import ExternalHttpProvider

API_VERSION = "2023-06-01"


class AnthropicProvider(ExternalHttpProvider):
    name = "anthropic"
    description = "Anthropic Messages API. Disabled by default; needs a key, external APIs enabled, and an owner-approved activation."
    official_host = "api.anthropic.com"
    path = "/v1/messages"

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self._key.get_secret_value(), "anthropic-version": API_VERSION}

    def _body(self, model: str, prompt: str, max_tokens: int) -> dict[str, Any]:
        return {"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}

    def _parse(self, data: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
        blocks = data.get("content")
        if not isinstance(blocks, list):
            raise ProviderError("anthropic: the response has no content")
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        if not text:
            raise ProviderError(f"anthropic: the response contained no text (stop_reason={data.get('stop_reason')})")
        u = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        usage = {"input_tokens": int(u.get("input_tokens", 0) or 0), "output_tokens": int(u.get("output_tokens", 0) or 0),
                 "stop_reason": str(data.get("stop_reason", ""))[:40]}
        return text, usage, str(data.get("model", ""))[:100]
