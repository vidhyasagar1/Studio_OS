# AI provider setup (Anthropic, OpenAI, local model)

Status: clients **Implemented and tested against a local mock server** (57 tests). **No live request has ever been made**: this
environment has no API keys, and live tests are opt-in. Do not read "implemented" as "proven against the real service": the first
live run is the first time the real API shape is exercised. Everything is **off by default**.

## What exists
| Provider | Name | Leaves the machine? | Key | Endpoint |
|---|---|---|---|---|
| Anthropic Messages API | `anthropic` | yes | `STUDIOOS_ANTHROPIC_API_KEY` | fixed: `https://api.anthropic.com` |
| OpenAI Chat Completions | `openai` | yes | `STUDIOOS_OPENAI_API_KEY` | fixed: `https://api.openai.com` |
| OpenAI-compatible local server (Ollama, LM Studio, llama.cpp, vLLM) | `local_model` | no | none | `STUDIOOS_LOCAL_MODEL_ENDPOINT`, **loopback only** |
| Human-in-the-loop Claude Code brief | `claude_assisted` | no | none | no API, no automation |
| Deterministic handlers | `deterministic` | no | none | built in |
| Generic placeholder | `external_api` | - | - | legacy; permanently refuses |

Not supported on purpose: reading Claude Code (or any other tool's) credentials or sessions; any other host; redirects; a configurable
base URL for external providers (the key can only ever be sent to the two official hosts).

## Safety model for the external providers (all must hold, on every call)
1. `STUDIOOS_EXTERNAL_API_ENABLED=true` (master switch) and a key in your untracked `.env` / process environment (`SecretStr`, never
   printed, scrubbed from every error text, absent from audit rows and the database - tested by scanning every table).
2. A **model name** (`STUDIOOS_DEFAULT_MODEL` or per task). StudioOS does not guess one.
3. The provider is **granted to the project** by a project admin (`grant_project_permission`).
4. An **owner-consumed activation**: two approvals (`external_api_activation`, `external_data_transfer`) decided by an approver or
   owner, then `activate()` by an owner who administers the project. It consumes both approvals and opens an activation with a **call
   limit (1-1000)** and **lifetime (at most 24 h)**. Any project admin can switch it off at once.
5. The project has an **approved budget with headroom**.
6. The **per-call gate** (`ProviderActivation.authorize`) counts the call atomically *before* anything is sent (10 threads racing for 3
   calls get exactly 3), is audited as `provider.call_authorized` / `provider.call_completed` / `provider.call_refused`, and records
   usage rows (calls, tokens). A client without the gate refuses every request (fail closed).
7. Only the prompt text is sent - no task metadata, files, memory or other credentials. The audit log keeps the prompt's length and a
   12-character hash, never its text. The answer is stored only in the execution record.
8. A timeout is reported as `timed_out` (outcome **uncertain**, `ai_executed` false) and is never retried unless the caller marked the
   request idempotent; a retry of a non-idempotent call needs a human (existing recovery rules).
`ai_executed` is true for these clients only when a real HTTP 2xx response was parsed into text and usage; `verified` stays false until a human verifies.

**Money:** costs are charged by the provider to the key's owner. StudioOS does **not** estimate or pay: it limits calls, requires a
budget with headroom, and records usage. A human records actual spend through the normal ledger path. Prices are not hard-coded.

## Setup (anthropic or openai)
1. Copy `.env.example` to `.env` (untracked). Set `STUDIOOS_EXTERNAL_API_ENABLED=true`, the key, and `STUDIOOS_DEFAULT_MODEL=<model>`.
   Restart StudioOS. Settings -> *AI provider setup* now shows the status (still `AVAILABLE` only in the technical sense).
2. Settings -> *AI provider setup* -> pick the provider and project. Grant it to the project (reason required).
3. *Request activation approvals* (written justification). Decide both in the Approval Center (approver/owner).
4. Enter the two approval ids, choose the maximum calls and hours, **Activate (owner only)**.
5. Run work as usual (scheduler / executions with provider `anthropic` or `openai`). *Switch off now* ends it.
The same steps exist as methods on `o.provider_activation` (`readiness`, `grant_project_permission`, `request_activation`, `activate`,
`revoke_activation`, `active_activation`).

## Setup (local model)
Run an OpenAI-compatible server on this machine (for example Ollama on `http://127.0.0.1:11434`), set
`STUDIOOS_LOCAL_MODEL_ENDPOINT` and `STUDIOOS_DEFAULT_MODEL`, restart. A non-loopback address is refused (status `NOT_CONFIGURED`,
reason "must be a loopback URL"). No key, no activation: nothing leaves the machine and nothing is paid. Normal task, agent and
project-access rules still apply.

## Tests
* `tests/security/test_wp7_clients.py` (38) - mock server: request shape and headers for both APIs, parsing, only the prompt is sent,
  host allow-list (any other host/scheme/port/userinfo refused), redirect refused and key not forwarded, 401/403/429/4xx/5xx without
  key leakage, malformed/empty/oversized responses, timeout semantics and retry rules, connection failures, gate refusal sends nothing.
* `tests/security/test_wp7_activation.py` (19) - end to end through the real execution adapter: nothing sent without an activation;
  exact call budget; approvals consumed once; no key/prompt/answer in any table or audit row; revoke, expiry, flag off, grant revoked,
  no budget, other project; concurrency; only an owner can activate; placeholders never activate; append-only rows; defaults off;
  local model on loopback without key or activation; non-loopback endpoints refused.
* `tests/live/test_live_providers.py` (3) - **opt-in, paid, skipped by default**. To run on purpose: set
  `STUDIOOS_LIVE_PROVIDER_TESTS=1` plus the key and `STUDIOOS_LIVE_<PROVIDER>_MODEL` (and `STUDIOOS_LIVE_LOCAL_ENDPOINT` /
  `STUDIOOS_LIVE_LOCAL_MODEL` for the local one). Each sends a 16-token request.

## Known limits
* Untested against the real services; response fields beyond text and token counts are ignored; no streaming, tools or images.
* One user message per call; no system prompt, no conversation history.
* Corporate TLS inspection/proxies for the external hosts rely on the OS/`requests` defaults (proxies are honoured for external hosts, never for loopback).
* The activation limits calls and time, not money; cost control still depends on the provider-side limits of your key.
