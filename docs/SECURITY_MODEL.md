# Security model (as implemented after Phase 9)

This document describes what the code actually enforces, where, and what it does **not** protect against. Every statement is backed by
tests (named in brackets). Anything not listed here must be treated as unprotected.

## 1. Trust boundary and principles
* StudioOS is a **single-process, local application**. Python code running inside the process is trusted (it can mint system
  principals); the dashboard, the CLI and imported data are not. There is no network authentication: the dashboard binds to
  `localhost` only (`tests/browser`, `test_filesystem.py`) and must not be exposed.
* **Authority comes from a verified `Principal`, never from a name string.** Plain names are accepted only as labels (agent/system
  requesters, legacy `open` projects) and never confer permission.
* Default deny. Every sensitive action has an explicit rule; an unknown action is refused and audited.
* Untrusted data (task text, memory, AI output, file contents, log text) is data, never instructions, and is escaped when rendered.

## 2. Identity and sessions (`core/identity.py`, migration 013)
| Item | Behaviour |
|---|---|
| Principal types | `human` (operator, passphrase), `agent` (issued by trusted code, no operator permissions), `system` (named component) |
| Signature | HMAC-SHA256 with a **per-process** key: forged/altered principals fail; all sessions end on restart |
| Expiry | `session_ttl_minutes` (human, default 480), 60 minutes for agent/system principals (minted fresh per use by infrastructure views) |
| Sign-out | recorded in `operator_sessions` (append-only; revocation is final) and enforced on every `verify` |
| Account state | a deactivated operator or one whose role changed fails `verify` immediately; deactivation also revokes their sessions |
| Lockout | 5 failed sign-ins lock the operator for 15 minutes; errors are generic (no user enumeration); every failure is audited without the passphrase |
| Names | reserved words (agent, system, claude, ...) cannot become operators |
| Administration | create / deactivate / **re-enable** / change role / inspect permissions / list sessions / end all sessions of an operator, all audited; nobody can change their own role or deactivate themself; the last active owner is protected (`test_phase9_identity_audit.py`, `test_identity.py`) |

## 3. Authorization layers (every layer must allow)
1. **Global permission** of a human (`owner`, `approver`, `operator`, `viewer` role permissions) via `identity.require_human`.
2. **Central policy** (`PolicyManager`): 26 domain rules (`enforce(domain, action, ...)`: provider, filesystem, git, unity, spending,
   budget, release, publishing, external, ...) plus **25 project actions** (`authorize(key, actor, project_id)`: `task.*`,
   `workflow.*`, `memory.*`, `approval.*`). Denials are audited (`policy.<key>`); sensitive allows are audited too.
3. **Project role** (`ProjectAccess`): `open` (legacy) or `members` projects; roles owner/admin/operator/reviewer/viewer; fine-grained
   capabilities in [`PROJECT_PERMISSION_MATRIX.md`](PROJECT_PERMISSION_MATRIX.md).
4. **Agent rule**: an agent principal may only touch the task assigned to it, in every project mode, and in a members-only project only
   while it has an open task there; some actions refuse agents outright (`review`, gates, workflow control, memory verification).
5. **Approvals and budget** where money or governance is involved (scoped, single-use approvals; headroom checks).
* **Studio ownership is not project membership.** A studio owner may administer *membership* and the access mode of any project
  (`project.manage_members`), nothing else: gates, execution mode, provider grants and activation need real project admin membership.

## 4. What `None` means (no principal)
`principal=None` is an **anonymous** caller: it reaches legacy `open` projects only and is refused for members-only projects (tasks,
memory, scheduler preview, director plan). In-process components that legitimately read across projects use an explicit
**infrastructure view** (`tasks.for_component("scheduler")`, `memory.for_component("runtime")`), which calls the service with a freshly
minted verified system principal named after the component (`system:scheduler`) (`test_phase9_authorization.py`).

## 5. Project isolation: what is enforced at the service boundary
Tasks (create/read/update/assign/transition/dependencies/archive/delete/review/gates, history, comments, deliverables), workflow runs
(create/start/pause/resume/cancel/recover/mode/stage), memory (read/write/review/verify/conflicts, IDOR-safe `get`), approvals tied to a
project (request/decide), production/deliverables/gates/release/recovery, Unity, budget spending and revisions, provider grants,
scheduler/director controls, membership. Tests iterate one real denial per policy key.
**Not isolated by project:** agent lifecycle, execution attestation/verification, reports, operator administration, settings and backups
(studio-level, guarded by global permissions only), and legacy `open` projects until an administrator transitions them
(`ProjectAccess.transition_to_members`, dry run first).

## 6. Approvals
Requesters are verified principals (agent/system labels are accepted as plain names because they hold no authority); a requester may not
decide their own request while another authorized approver exists (a sole eligible approver may, and the decision is recorded as
`self_decided`); project-bound decisions need project `review`; approvals are scoped, expire, are single-use and immutable (DB triggers).

## 7. Money
Amounts are stored as **integer minor units** (schema 18): `amount_minor`, `max_amount_minor`, `approved_budget_minor`. The number of decimals
follows the currency (`currency_exponents`: USD/EUR/GBP/CAD/AUD/CHF/SEK 2, JPY 0, KWD 3; a test keeps the table equal to `core/money.py`).
Input is converted exactly with `Decimal` and anything with more decimals than the currency allows is refused, never rounded. Insert guards
refuse fractional, negative or over-limit values even for direct SQL; the ledger, allocations, limits and reservations are append-only. The
migration recorded rows and totals before and after per column (`money_migration_log`) and aborts and rolls back on any difference. No payment
processing exists.

## 8. Memory
Trust is derived from the writing principal (no caller-controlled trust level); agent-generated memory stays untrusted until a verified
human with `verify_memory` and project `review` verifies it; retrieved memory is data. Reads and writes are project-isolated.

## 9. Audit (`governance/audit_manager.py`)
Append-only (triggers) with `uid`, timestamp, actor, verified flag, category, action, entity, project, result, correlation id and details.
Each new row is hash-chained to its predecessor (the database itself refuses an unhashed row). `verify_integrity()` detects edited, deleted,
reordered or injected rows, sequence gaps and altered checkpoints even if the triggers are dropped. **Checkpoints** (event id, chain head,
count, time, HMAC with a key stored OUTSIDE the database in `data/audit_anchor.key`) and **exported anchors** detect truncation of everything
up to the newest checkpoint. `audit_chain_boundary` records where the chain starts: rows written before migration 013 are preserved unchanged
and never given fabricated hashes. **Limits:** events written after the newest checkpoint can still be dropped undetected; someone holding both the
database and the anchor key can rebuild a consistent chain; the chain proves integrity, not authorship. Secrets are redacted by pattern and by
key name before storage and in logs.

## 10. Other boundaries
* Filesystem: every user path goes through `PolicyManager.resolve_path` -> `FileAccessPolicy` (approved roots, traversal/junction safe).
* Git: read-only allowlist with redaction; mutating/protected operations need approvals.
* Unity: disabled by default; registered projects inside approved roots only; fixed editor allowlist; `shell=False`; runs tied to a task;
  success needs evidence, not just exit code 0.
* AI providers: Anthropic, OpenAI and a loopback local model have clients, **off by default and tested against a local mock server only**.
  An external request leaves the machine only with the master switch, an operator-supplied key, a project grant, an OWNER-consumed
  activation (two approvals; bounded calls and lifetime), budget headroom and the per-call gate, which counts the call atomically before
  sending and audits it without the prompt. Hosts are fixed to the two official ones; redirects are refused; keys are scrubbed from errors.
* Backups: encrypted with Windows DPAPI (current user), in-memory snapshot (no plaintext file), checksummed manifest, verified restore,
  explicit confirmation, atomic live replacement after a pre-restore backup, owner-only restore and retention.
* Director plans and workflow outcomes: a plan is a stored draft that a human with approve_requests must approve and an operator must
  instantiate; AI-assisted proposals come from local providers only and are validated against registered workflows; outcomes (skip,
  bounded rework) are recorded by verified humans only and are append-only.
* Concurrency: one SQLite connection is shared by all dashboard sessions; every call runs under its lock and returns a fully fetched
  result (thread-safe), writers use `BEGIN IMMEDIATE`; a two-connection race cannot overspend a budget (tested).
* Dashboard: backend enforcement, controls hidden when not permitted, confirmation for destructive actions, one `unsafe_allow_html`
  (static CSS), hostile-payload and real-browser tests.

## 11. Residual risks (honest list)
1. In-process trust: any code in the process can mint system principals; there is no OS-level isolation.
2. The live SQLite database is unencrypted; backups are encrypted but bound to the Windows user profile (no key export); local passphrase
   authentication only; no TLS (none exists; localhost only); sessions end on restart.
3. Legacy `open` projects still accept plain-string actors and global-permission-only access until an administrator transitions them
   (the transition has an impact report, recommendations, a dry run and an audit).
4. Audit: events after the newest checkpoint, and an attacker holding both the database and the anchor key (see section 9).
5. The real external AI services were never called: the clients are verified against mocks only. Costs are limited by calls, time and the
   project budget, not by a price table; actual spend still needs a human to record it.
6. Real Unity validation covers one patch version, Windows Mono builds and a small disposable game; a build that passes every evidence
   check can still be unplayable (a smoke run is what proves it).
7. Performance is measured on one machine with small data; very large databases and memory use are untested.
