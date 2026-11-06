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
2. **Central policy** (`PolicyManager`): 27 domain rules (`enforce(domain, action, ...)`: provider, filesystem, git, unity, spending,
   budget, release, publishing, external, ...) plus **23 project actions** (`authorize(key, actor, project_id)`: `task.*`,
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
Amounts are validated with `Decimal` (max 2 decimals, 0..10,000,000) and all arithmetic is done in exact integer minor units. SQLite has
no decimal type, so columns remain `REAL` holding clean two-decimal values; migration 014 triggers refuse malformed direct writes. The
ledger, allocations, limits and reservations are append-only. No payment processing exists.

## 8. Memory
Trust is derived from the writing principal (no caller-controlled trust level); agent-generated memory stays untrusted until a verified
human with `verify_memory` and project `review` verifies it; retrieved memory is data. Reads and writes are project-isolated.

## 9. Audit (`governance/audit_manager.py`)
Append-only (triggers) with `uid`, timestamp, actor, verified flag, category, action, entity, project, result, correlation id and details
(reasons live in details). Each new row is hash-chained to its predecessor; `verify_chain()` detects edited, deleted, reordered or
injected rows even if the triggers are dropped. **Limits:** rows written before migration 013 are unchained; truncation of the newest rows
is not detectable from inside the database (record the head hash in backups/health reports); the chain proves integrity, not authorship.
Secrets are redacted by pattern and by key name (`password`, `api_key`, `token`, `session_id`, ...) before storage and in logs.

## 10. Other boundaries
* Filesystem: every user path goes through `PolicyManager.resolve_path` -> `FileAccessPolicy` (approved roots, traversal/junction safe).
* Git: read-only allowlist with redaction; mutating/protected operations need approvals.
* Unity: disabled by default; registered projects inside approved roots only; fixed editor allowlist; `shell=False`; runs tied to a task;
  success needs evidence, not just exit code 0.
* AI providers: local providers only; **no external provider can be activated** (no client exists). An external provider additionally
  needs a per-project grant. Capabilities, health and cost interfaces never contact a network.
* Dashboard: backend enforcement, controls hidden when not permitted, confirmation for destructive actions, one `unsafe_allow_html`
  (static CSS), hostile-payload and real-browser tests.

## 11. Residual risks (honest list)
1. In-process trust: any code in the process can mint system principals; there is no OS-level isolation.
2. Unencrypted SQLite; local passphrase authentication only; no TLS (none exists); sessions end on restart.
3. Legacy `open` projects still accept plain-string actors and global-permission-only access until transitioned.
4. Centralized enforcement is not 100%: agent lifecycle, attestation/verification, reports, operator/settings administration and
   workflow definition registration are authorized by service-local checks.
5. Audit truncation and pre-013 rows are not covered by the chain.
6. Money columns are `REAL` (guarded, but not native minor units).
7. Real Unity validation covered a minimal probe project only; no real AI provider exists.
