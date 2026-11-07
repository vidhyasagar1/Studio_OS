"""OpenAI Chat Completions client (HTTPS to api.openai.com only; see http_chat.py for the safety properties).

Key from STUDIOOS_OPENAI_API_KEY only. Requests are paid by the key's owner; StudioOS gates and records them but never pays."""
from __future__ import annotations

from typing import Any

from ..core.exceptions import ProviderError
from .http_chat import ExternalHttpProvider


def parse_chat_completion(name: str, data: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """Shared by OpenAI and OpenAI-compatible local servers."""
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProviderError(f"{name}: the response has no choices")
    msg = choices[0].get("message")
    text = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(text, str) or not text:
        raise ProviderError(f"{name}: the response contained no text (finish_reason={choices[0].get('finish_reason')})")
    u = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    usage = {"input_tokens": int(u.get("prompt_tokens", 0) or 0), "output_tokens": int(u.get("completion_tokens", 0) or 0),
             "stop_reason": str(choices[0].get("finish_reason", ""))[:40]}
    return text, usage, str(data.get("model", ""))[:100]


class OpenAIProvider(ExternalHttpProvider):
    name = "openai"
    description = "OpenAI Chat Completions API. Disabled by default; needs a key, external APIs enabled, and an owner-approved activation."
    official_host = "api.openai.com"
    path = "/v1/chat/completions"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key.get_secret_value()}"}

    def _body(self, model: str, prompt: str, max_tokens: int) -> dict[str, Any]:
        return {"model": model, "max_completion_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}

    def _parse(self, data: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
        return parse_chat_completion(self.name, data)
