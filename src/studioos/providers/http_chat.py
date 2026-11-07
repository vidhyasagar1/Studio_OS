"""Shared, deliberately small HTTP chat client used by the Anthropic, OpenAI and local-model providers.

Safety properties (each has a test against a local mock server; nothing here talks to a real service unless an operator has
configured a key, enabled external APIs and an owner has approved an activation):

  * The base URL is validated: either the provider's ONE official https host, or a loopback address (the local model and the tests).
    No other host, no `user:pass@`, no query string. There is no environment variable that changes the host, so a key can never be
    pointed at an arbitrary server by configuration.
  * Redirects are never followed (a redirect would carry the key to another host).
  * Keys are `SecretStr`s, put into a header at call time only, and scrubbed from every error text this module produces.
  * Request and response sizes are bounded; the timeout is bounded; a timeout is reported as TIMED_OUT (outcome uncertain) and is
    never retried unless the caller marked the request idempotent (see `execute_with_retry`).
  * External providers fail CLOSED: without an injected `CallGate` they refuse every request. The gate (see
    `providers/activation.py`) is where activation, project permission, call budget and audit are enforced per call.
  * Only the prompt text is sent: no task metadata, no files, no memory, no credentials of any other tool. The prompt itself is
    never written to the audit log or to usage rows (only its length and a short hash)."""
from __future__ import annotations

import hashlib
import json
import time
from abc import abstractmethod
from typing import Any, Optional, Protocol
from urllib.parse import urlsplit

import requests
from pydantic import SecretStr

from ..core.exceptions import ProviderDisabled, ProviderError
from ..core.models import ExecutionStatus, ProviderStatus
from .base import AIProvider, ProviderCapabilities, ProviderRequest, ProviderResult

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_PROMPT_CHARS = 200_000
MAX_RESPONSE_BYTES = 4_000_000
MAX_OUTPUT_TOKENS = 8192
USER_AGENT = "StudioOS-provider-client/1"


class ProviderTimeout(ProviderError):
    """The request timed out: the provider may or may not have processed it."""


class CallGate(Protocol):
    """Per-call authorization for providers that leave the machine. `authorize` raises ProviderError to refuse and returns an
    opaque ticket; `complete` records the outcome (usage), never the prompt."""
    def authorize(self, request: ProviderRequest, provider: str) -> Any: ...
    def complete(self, ticket: Any, result: ProviderResult) -> None: ...


def validate_base_url(url: Any, *, official_host: Optional[str], allow_loopback: bool) -> str:
    if not isinstance(url, str) or not url.strip() or len(url) > 300:
        raise ProviderError("a base URL is required")
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        raise ProviderError("the base URL must be http(s) with a host")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ProviderError("the base URL must not contain credentials, a query string or a fragment")
    try:
        port = parts.port
    except ValueError:
        raise ProviderError("the base URL has an invalid port") from None
    if host in LOOPBACK_HOSTS and allow_loopback:
        pass
    elif official_host and host == official_host:
        if parts.scheme != "https" or port not in (None, 443):
            raise ProviderError(f"{official_host} must be reached over https on the default port")
    else:
        allowed = ([official_host] if official_host else []) + (sorted(LOOPBACK_HOSTS) if allow_loopback else [])
        raise ProviderError(f"host '{host}' is not allowed for this provider (allowed: {', '.join(allowed)})")
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"


def scrub(text: Any, *secrets: Optional[SecretStr]) -> str:
    out = str(text)
    for s in secrets:
        raw = s.get_secret_value() if isinstance(s, SecretStr) else s
        if raw and len(raw) >= 4:
            out = out.replace(raw, "[REDACTED-SECRET]")
    return out


def prompt_fingerprint(prompt: str) -> dict[str, Any]:
    return {"prompt_chars": len(prompt), "prompt_sha256_prefix": hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12]}


class HttpChatProvider(AIProvider):
    """Template: subclasses define the endpoint, headers, body and response parsing."""
    path = ""
    official_host: Optional[str] = None
    allow_loopback = False
    needs_key = False

    def __init__(self, *, base_url: str, api_key: Optional[SecretStr] = None, default_model: str = "unconfigured",
                 gate: Optional[CallGate] = None, max_output_tokens: int = 1024, session: Optional[requests.Session] = None):
        self.base_url = validate_base_url(base_url, official_host=self.official_host, allow_loopback=self.allow_loopback)
        self._key = api_key
        self.default_model = default_model
        self.gate = gate
        self.max_output_tokens = max(1, min(int(max_output_tokens), MAX_OUTPUT_TOKENS))
        host = (urlsplit(self.base_url).hostname or "").lower()
        self._session = session or requests.Session()
        if host in LOOPBACK_HOSTS:
            self._session.trust_env = False            # never route local traffic through a proxy

    # ---- subclass hooks
    @abstractmethod
    def _headers(self) -> dict[str, str]: ...

    @abstractmethod
    def _body(self, model: str, prompt: str, max_tokens: int) -> dict[str, Any]: ...

    @abstractmethod
    def _parse(self, data: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
        """-> (text, usage, model). Raise ProviderError when the response does not look like a completion."""

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(runs_locally=not self.external, sends_data_externally=bool(self.external))

    # ---- execution
    def _model_for(self, request: ProviderRequest) -> str:
        model = (request.model or "").strip()
        if model in ("", "unconfigured"):              # the task carries the studio default: fall back to this provider's own
            model = self.default_model
        if not model or model == "unconfigured":
            raise ProviderError(f"{self.name}: no model is configured (set STUDIOOS_DEFAULT_MODEL or choose one per task)")
        if len(model) > 100 or not all(c.isalnum() or c in "._:-/" for c in model):
            raise ProviderError(f"{self.name}: invalid model name")
        return model

    def _guard(self, request: ProviderRequest) -> Any:
        """Hook run before any network activity. External providers require the gate."""
        return None

    def execute(self, request: ProviderRequest) -> ProviderResult:
        st = self.status()
        if st != ProviderStatus.AVAILABLE:
            raise ProviderDisabled(f"{self.name} is {st.value}: {self.status_reason()}")
        if not isinstance(request.prompt, str) or not request.prompt.strip():
            raise ProviderError("the prompt is empty")
        if len(request.prompt) > MAX_PROMPT_CHARS:
            raise ProviderError(f"the prompt is longer than {MAX_PROMPT_CHARS} characters")
        model = self._model_for(request)
        ticket = self._guard(request)                   # raises (nothing sent) unless authorized
        max_tokens = request.metadata.get("max_tokens", self.max_output_tokens)
        max_tokens = max(1, min(int(max_tokens), MAX_OUTPUT_TOKENS)) if isinstance(max_tokens, int) and not isinstance(
            max_tokens, bool) else self.max_output_tokens
        started = time.monotonic()
        try:
            data = self._post(self._body(model, request.prompt, max_tokens), request.timeout_seconds)
            text, usage, answered_by = self._parse(data)
        except ProviderTimeout as e:
            result = ProviderResult(provider=self.name, model=model, status=ExecutionStatus.TIMED_OUT, ai_executed=False,
                                    error=str(e), duration_ms=int((time.monotonic() - started) * 1000),
                                    usage={"outcome": "uncertain: the provider may have processed the request"})
            self._complete(ticket, result)
            return result
        except ProviderError as e:
            self._complete(ticket, ProviderResult(provider=self.name, model=model, status=ExecutionStatus.FAILED,
                                                  error=str(e)[:300]))
            raise
        result = ProviderResult(provider=self.name, model=answered_by or model, status=ExecutionStatus.EXECUTED,
                                ai_executed=True, text=text, usage=usage, duration_ms=int((time.monotonic() - started) * 1000))
        self._complete(ticket, result)
        return result

    def _complete(self, ticket: Any, result: ProviderResult) -> None:
        if ticket is not None and self.gate is not None:
            try:
                self.gate.complete(ticket, result)
            except Exception:                           # accounting must never mask the provider outcome
                pass

    def _post(self, body: dict[str, Any], timeout: float) -> dict[str, Any]:
        url = self.base_url + self.path
        try:
            resp = self._session.post(url, headers={**self._headers(), "Content-Type": "application/json",
                                                    "User-Agent": USER_AGENT},
                                      data=json.dumps(body).encode("utf-8"), timeout=(min(timeout, 10.0), timeout),
                                      allow_redirects=False, stream=True)
        except (requests.ConnectTimeout, requests.ConnectionError):
            raise ProviderError(f"{self.name}: could not connect to {urlsplit(url).netloc} (nothing was sent)") from None
        except requests.Timeout:
            raise ProviderTimeout(f"{self.name}: the request timed out after {timeout:g}s") from None
        except requests.RequestException as e:
            raise ProviderError(scrub(f"{self.name}: request failed ({type(e).__name__})", self._key)) from None
        try:
            if 300 <= resp.status_code < 400:
                raise ProviderError(f"{self.name}: a redirect was refused (HTTP {resp.status_code}); credentials are never forwarded")
            raw = b""
            for chunk in resp.iter_content(64 * 1024):
                raw += chunk
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise ProviderError(f"{self.name}: the response is larger than {MAX_RESPONSE_BYTES} bytes and was discarded")
        except requests.Timeout:
            raise ProviderTimeout(f"{self.name}: the response timed out after {timeout:g}s") from None
        except requests.RequestException:
            raise ProviderError(f"{self.name}: the connection broke while reading the response") from None
        finally:
            resp.close()
        status = resp.status_code
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            data = None
        if status in (401, 403):
            raise ProviderError(f"{self.name}: authentication was refused (HTTP {status}); check the key and its permissions")
        if status == 429:
            raise ProviderError(f"{self.name}: rate limited or out of quota (HTTP 429)")
        if status >= 400:
            detail = ""
            if isinstance(data, dict):
                err = data.get("error")
                detail = err.get("message", "") if isinstance(err, dict) else str(err or "")
            raise ProviderError(scrub(f"{self.name}: HTTP {status} {detail[:300]}".strip(), self._key))
        if not isinstance(data, dict):
            raise ProviderError(f"{self.name}: the response was not valid JSON")
        return data


class ExternalHttpProvider(HttpChatProvider):
    """A provider that sends the prompt to a third party. Disabled unless configured, keyed, and gated per call."""
    external = True

    def __init__(self, *, enabled_by_config: bool = False, **kw: Any):
        kw.setdefault("base_url", f"https://{self.official_host}")
        super().__init__(**kw)
        self._enabled_by_config = bool(enabled_by_config)

    def status(self) -> ProviderStatus:
        if not self._enabled_by_config:
            return ProviderStatus.DISABLED
        if self._key is None or not self._key.get_secret_value().strip():
            return ProviderStatus.NOT_CONFIGURED
        return ProviderStatus.AVAILABLE

    def status_reason(self) -> str:
        if not self._enabled_by_config:
            return "disabled by configuration (STUDIOOS_EXTERNAL_API_ENABLED=false)"
        if self.status() is ProviderStatus.NOT_CONFIGURED:
            return "enabled, but no API key is configured (the value is never shown)"
        return ("configured; every project still needs an owner-approved activation (data transfer + provider activation), "
                "a project grant and a call budget before anything is sent")

    def _guard(self, request: ProviderRequest) -> Any:
        if self.gate is None:
            raise ProviderDisabled(f"{self.name}: no call authorization is wired; external requests are refused")
        return self.gate.authorize(request, self.name)

    def describe(self) -> dict[str, Any]:
        d = super().describe()
        d["external"] = True
        d["key"] = "set" if self._key is not None else "not set"
        return d
