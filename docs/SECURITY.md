# Security

Status: Phase 1.1 hardening plus Phases 2-5 (see `SECURITY_REVIEW.md` for the review done before building them). This document separates what is **implemented and tested** from what is
**planned** or **not covered**. If it is not in the first two sections, do not rely on it.

## 1. Threat model (what these controls are for)

Protected against: **untrusted input** - text typed in the dashboard or CLI, content produced by AI/agents, names and
parameters passed to service methods, files and paths supplied by a user.

NOT protected against: **code running inside the StudioOS process** (it can read the signing key, call
`IdentityService.issue_*`, or `approvals.consume`), **anyone with file access to the SQLite file** (they can drop
triggers or edit tables), a compromised OS account, or network attackers (the dashboard has no TLS and is meant for
`localhost`). See section 6.

## 2. Identity and authorization (implemented)

* **Authority is a signed `Principal` object, never a name.** A `str` actor is only an *unverified audit label*;
  every governed operation rejects it (`AuthenticationError: a name string is not proof of identity`).
* **Human principals** come only from `IdentityService.authenticate(name, passphrase)` against a configured
  **operator** (scrypt N=2^14,r=8,p=1 with per-operator salt; passphrase min 12 chars; 5 failures => 15 min lockout;
  generic error messages, so no user enumeration; failures audited).
* **Operator names** may not contain reserved words (`agent system bot claude assistant workflow automation admin ...`).
  The first operator must be `owner` and is bootstrapped through the local CLI (`operator-add`); the dashboard
  cannot create operators. Later operators need an owner.
* **Agent / system principals** are issued by trusted infrastructure (`StudioOrchestrator.agent_principal`,
  `IdentityService.issue_system`), carry **no operator permissions**, and expire after 60 minutes. An inactive agent
  cannot be issued one, and an already-issued one stops working for memory when the agent is deactivated.
* **Every principal is HMAC-SHA256 signed** with a per-process random key. Services re-verify signature, expiry,
  sign-out, and the operator's **current** role/active flag in the database on each governed call, so edited,
  forged, expired, signed-out, demoted or deactivated principals are refused. Sessions end when the process restarts.

| Role | Permissions |
|---|---|
| `owner` | all, including `change_governance` and `manage_operators` |
| `approver` | operate, review_tasks, attest_ai, verify_results, verify_memory, write_studio_memory, **approve_requests**, **approve_budget**, record_expenditure |
| `operator` | operate, review_tasks, attest_ai, verify_results |
| `viewer` | none (read-only in the dashboard) |

Governed operations and the permission they require (all need a **verified human**; agent/system principals can never hold them):

| Operation | Permission |
|---|---|
| decide / revoke an approval | `approve_requests` |
| review a task (review -> completed / revision_required) | `review_tasks` |
| attest that Claude produced an output / verify a result | `attest_ai` / `verify_results` |
| set an approved budget | `approve_budget` |
| record actual expenditure | `record_expenditure` |
| verify (elevate) AI-written memory / write studio memory | `verify_memory` / `write_studio_memory` |
| add, change or remove a task's approval requirement | `change_governance` |
| record a *successful* Unity build, seed demo data, change log level | `operate` |
| create/deactivate operators, change roles | `manage_operators` |

## 3. Approval requirements (implemented)

* Categories: purchase, paid subscription, external publish, destructive operation, production release, protected Git operation.
* Approvals are **single-use**, **category-specific**, **expiring** (default 72 h) and **revocable**. Spend approvals
  (purchase / paid subscription) are additionally **scoped to a project, a maximum amount and a currency**.
* Gated tasks: a task created with an `approval_category` cannot start (`assigned -> in_progress`) without a matching,
  unrevoked approval, which is consumed atomically with the transition. The approval id is stored on the task and
  **re-validated at the execution boundary** (`ExecutionAdapter.run`), so revoking it stops further execution.
* The gate **cannot be removed or changed** through `update_task` (rejected) or any other service path. Only
  `set_approval_requirement` (owner, audited with reason and old/new value, only before work starts) can. Database
  triggers enforce the same rule against other code paths: `approval_category` cannot change outside that operation,
  `gate_approval_id` must reference a valid consumed approval, and a gated task cannot enter `in_progress` without one.
* An approval cannot be written as `approved` by raw SQL unless `decided_by` is an **active owner/approver operator**.

## 4. Memory trust (implemented)

Trust is **derived from the verified principal**; there is no caller-supplied trust or `source_type`.

| Writer | Studio memory | Project memory | Agent memory | Stored trust |
|---|---|---|---|---|
| human (owner/approver) | yes | yes | yes | `human` |
| human (operator) | no | yes | yes | `human` |
| agent | **never** | yes | only its own | `ai_unverified` |
| system | no | yes | yes | `system` |

An agent editing a human entry downgrades it to `ai_unverified`. Only `verify()` by a human with `verify_memory`
elevates trust. Updates require the version you read (optimistic concurrency); version history is append-only
(database triggers); provenance changes are audited; project memory is isolated (id lookups can be project-scoped).

## 5. Expenditure controls (implemented)

* The `paid=False` escape hatch **no longer exists**. Non-financial usage (time, quotas) goes to `usage_records`
  and can never change budget totals.
* An actual expenditure requires **all** of: positive amount (<= 2 decimals, finite, bounded), currency equal to the
  project's allocation currency, project, expense category, unique reference (invoice/receipt id), an **approved
  allocation with headroom**, a valid scoped single-use approval, a verified human recorder with
  `record_expenditure`, and it writes an audit record. Duplicates (same reference) and overspend are rejected under a
  `BEGIN IMMEDIATE` transaction; if anything after approval consumption fails, the whole operation rolls back.
* **Rejected attempts are recorded** (`budget_rejections` + audit) with who tried what and why.
* The ledger (`budget_entries`), allocations and rejections are **append-only** (triggers). `projects.approved_budget`
  can change only together with a new allocation row. DB triggers also refuse any `actual` row lacking an approval,
  positive amount or reference.

## 6. Dashboard, files, Git, timeouts (implemented)

* **HTML injection.** Untrusted text never reaches `unsafe_allow_html`. The only such call is a **static CSS constant**
  (enforced by a test). Text embedded in Markdown goes through `md_escape` (no HTML, links, images, emphasis, math,
  emoji codes); long untrusted content (descriptions, memory, AI output, instructions) is shown with `st.text`.
  Tests inject script/event-handler/link/image/malformed/special-character payloads into every field and verify
  rendering, and a meta-test proves the checker fails on the old vulnerable patterns. *Not verified in a real browser.*
* **Filesystem.** Dashboard/CLI paths (Unity validation, XML ingestion, Markdown import, build evidence) must be
  absolute and resolve (following symlinks/junctions) inside configured roots (`STUDIOOS_UNITY_ROOTS`,
  `STUDIOOS_IMPORT_ROOTS`, `STUDIOOS_EVIDENCE_ROOTS`; defaults are specific repo folders). `..`, UNC/device paths,
  alternate data streams and NUL bytes are rejected; file type and size are enforced; the check happens **before**
  existence so outside paths give one identical answer (no existence oracle). `health_check` fails if a root is a
  drive root, the home folder or the repo's parent. A NTFS-junction escape test passes; the symlink escape test needs
  a privilege that is not available on this machine and was skipped.
* **Git.** `GitInspector` runs fixed-argv `git` with `shell=False`, an allowlist of read-only commands, a timeout, a
  minimal environment, `GIT_TERMINAL_PROMPT=0`, and `-c core.fsmonitor=false`. Credentials in URLs, token forms and
  `key=value` secrets are redacted from output, errors and logs. Mutating Git operations are not implemented.
* **Timeouts.** Python cannot kill a thread. A timed-out *thread* handler is reported as `timed_out` with an explicit
  error and `may_still_be_running=true` (a test proves it keeps running). Handlers that need **enforceable**
  termination are registered as *process-isolated* (`register_isolated_handler("pkg.mod:fn")`): they run in a spawned
  process that is terminated, then killed, and the result records whether termination was confirmed (a test proves
  the process cannot finish its work after a timeout). The built-in handler is thread-based and only produces a
  template; nothing is claimed stopped unless it was.
* **Other.** Secrets are `SecretStr` and redacted from logs/audit; `audit_log` is append-only; YAML is `safe_load`;
  NUnit XML rejects DTD/entities; SQL is parameterised (the f-string SQL only joins fixed fragments); no network
  client exists; external AI API execution is disabled and unimplemented.

## 6b. Controls added in Phases 2-5 (implemented and tested)
* **Agent lifecycle authority.** Pausing/disabling an agent is open to anyone (fail-safe); re-enabling needs a verified
  human with `operate`; the BUSY/READY/ERROR bookkeeping needs the trusted runtime (verified SYSTEM principal); agent
  principals can never change any agent's state. State changes are compare-and-swap and recorded append-only.
* **Execution.** Only a verified human operator or the scheduler/system may trigger execution (policy
  `agent.execute_task`); agents cannot trigger their own. A provider that is not `AVAILABLE` is never called. Agent context is
  labelled as data, contains only human-reviewed/verified memory, and outputs are validated for credential-looking strings.
* **Messaging.** Only verified agent principals can send; messages are append-only, project-bounded and never change task,
  budget or approval state; delegation goes through the task manager.
* **Approvals.** Risk classification (cannot be lowered), evidence/reason for the new external categories, an owner threshold
  for large spend/budget changes, revocation, and database-enforced immutability of requests and decisions.
* **Budget.** Reservations and category limits; budget *revisions* need an approved `budget_change`; every rejection is
  recorded. Spending is also blocked on projects that are not active (policy `spending.*`).
* **Policy engine.** Default-deny; denials audited with `result=denied`. Some rules are wired (execution, scheduling,
  spending, budget change) and some are evaluate-only (see `GOVERNANCE.md`).
* **Memory.** Five verification statuses derived from the verified writer; authoritative (`human_verified`) entries cannot be
  changed by agents or rewritten by raw SQL; FTS5 queries are built from quoted tokens only (no operator/SQL injection);
  retrieval visibility is studio + the requested project/agent only.
* **Scheduler.** Sequential, bounded, deduplicating, project-scoped; refuses agent callers; every decision recorded.
* **Audit.** Entries carry `project_id` and `result`; authentication failures, lockouts, policy denials, refused approval
  decisions and rejected expenditures are recorded as `denied`.
* **Migrations.** Foreign-key-off rebuilds commit only if `foreign_key_check` is clean and roll back otherwise.

## 6c. Controls added in Phases 6-8 (implemented and tested)
* **Unity confinement:** registration only inside `STUDIOOS_UNITY_ROOTS` (links followed; `..`, UNC and relative paths refused), real Unity
  folders only, no overlap, one per project; the registered path is re-validated on every use; asset files must lie inside that
  project's folder. Inspection is read-only (tree-hash test).
* **Subprocess safety:** Unity runs only when explicitly enabled and a fixed editor path exists; `shell=False`, argument lists with
  allowlisted values, controlled cwd, timeout with process-tree kill, audit; success requires evidence. A test asserts the module
  never uses `shell=True`/`os.system`.
* **Execution modes:** `planning_only` blocks scheduler and Unity execution; unattended runs need `bounded_local` (owner-set), one
  task per tick, local providers only. No unrestricted mode.
* **Deliverables/gates/releases:** versions immutable, approved content frozen (service + trigger), reviews human-only, gates
  evaluated from evidence by humans/system (never agents), release candidate only when every blocker is cleared, release approval is a
  critical `production_release` approval consumed once, and `publish()` is always denied.
* **Recovery:** bounded retries, no retry of policy/permanent failures, non-idempotent actions need an explicit human confirmation.
* **Dashboard:** same escaping rules; the new pages are covered by the hostile-payload suite.
Limits recorded at the time of Phases 6-8 (historical): operators were not scoped per project; C# inspection is regex-based (still true);
Unity execution was untested against a real editor; no browser-level test. **Current state: per-project roles, a real-browser suite and a
minimal real-Unity validation now exist; the up-to-date residual risks are in `SECURITY_MODEL.md` section 11.**

## 7. Known limitations and residual risks (read these)

1. **In-process trust boundary.** Any Python code in the process can read the signing key, mint agent/system
   principals, or call `approvals.consume()` (consumption is not authenticated; *decisions* are). Agents are
   configuration, not sandboxed code. Real isolation needs process separation or OS-level identity (Phase 2).
2. **Local passphrase auth only.** No MFA, no SSO, no password-reset flow. `STUDIOOS_OPERATOR_PASSPHRASE`, if used,
   lives in the process environment. Sessions are per process and end on restart.
3. **Dashboard has no TLS or network hardening.** Use on `localhost` only. The `viewer` role is enforced in the
   dashboard layer (services accept plain-string actors for *non-governed* edits such as titles and descriptions;
   those are recorded as unverified in the audit log).
4. **SQLite protections are tamper-resistant, not tamper-proof.** Triggers and the `operators` table can be changed
   by anyone with file access. The live database is unencrypted; backups made by StudioOS are encrypted with Windows DPAPI
   (bound to the Windows user profile, see `BACKUP_RESTORE.md`).
5. **Money is stored as integer minor units** (schema 18, per-currency precision; see `DATABASE.md`). No payment processing exists.
   Revoking a *consumed* spend approval does not reverse recorded ledger entries.
6. **Heuristics:** reserved-name blocking and log redaction are pattern-based and can miss novel forms. Markdown
   escaping was verified with AppTest, not a browser.
7. **Application guards cannot stop a direct `git push`.** Enable GitHub branch protection on `main`.
8. **Process-isolated handlers** must be importable by name; a killed handler may leave partial side effects on disk.
9. **Phase 2-5 limits:** the policy engine is only partly the single enforcement point (several rules are evaluate-only);
   a crashed execution leaves a `scheduled` row that blocks re-execution until a verified human closes it with
   `ExecutionAdapter.abandon` (recovery reports it; it is never cleared automatically); `human_verified` memory is protected from rewrites but raw SQL can still *assign* that status;
   `external_communication` approvals exist as a request type but no feature consumes it (the feature does not exist);
   `external_api_activation` and `external_data_transfer` are consumed only by the provider activation (see `AI_PROVIDER_SETUP.md`); thread-based handlers still cannot be force-stopped (only
   process-isolated handlers can); the Studio Director and workflow selection are keyword rules, not AI.
10. Planned (Phase 2, **not implemented**): OS-user/SSO identity, process-separated agents, MFA, encryption at rest,
   integer-cents ledger, signed releases, automated dependency/secret scanning in CI.

## 8. Original audit findings -> status

| Finding | Fix | Regression tests |
|---|---|---|
| Names like Claude/Agent Smith/automation accepted as humans | Principal-based identity; denylist removed | `tests/security/test_identity.py` |
| `update_task(approval_category=None)` removed a gate | Field removed; governed `set_approval_requirement`; DB triggers; boundary re-check | `tests/security/test_gate_bypass.py` |
| Agent could pass `source_type="human"` | Parameter removed; trust derived from principal | `tests/unit/test_memory.py` |
| `paid=False` recorded spend with no controls | Removed; ledger rules + triggers; usage records split off | `tests/security/test_budget_controls.py` |
| HTML injection via `unsafe_allow_html` | Escaped/native rendering; single static CSS use | `tests/security/test_html_injection.py` |
| Unrestricted dashboard file paths | `FileAccessPolicy` roots | `tests/security/test_filesystem.py` |
| `git remote -v` could expose credentials | Redaction everywhere | `tests/security/test_git_redaction.py` |
| Timed-out handler thread keeps running | Honest reporting + process isolation | `tests/security/test_timeouts.py` |
| (found during remediation) path policy was an existence oracle | Containment checked before existence | `test_filesystem.py` |
| (found during remediation) Streamlit legacy `pages/` discovery crashed after any widget click | Package renamed `dashboard/views/` | `test_dashboard.py::test_full_app_sign_in_flow` |

## 6d. Controls added in the continuation (implemented and tested)
Project membership with five roles (separate from studio roles, audited, append-only history), project capability checks inside the policy
engine, a single policy door for user-supplied paths, policy-enforced provider/git/record_build/project-status/memory-read decisions,
immutable Unity run evidence, editor-executable allowlist, Unity runs tied to a task, an external-provider activation gate that cannot
succeed, opt-in real-browser tests (XSS payloads, authentication, isolation, localhost binding). Limits: see `SECURITY_REVIEW.md`
("Review 3") and the inventory of service-local checks in `GOVERNANCE.md`.

## 6e. Controls added in Phase 9 (implemented and tested)
Central project-action policy, anonymous vs infrastructure access, project-isolated workflows/memory/approvals/reports, separation of
duties, exact minor-unit money arithmetic with DB guards, audit hash chain with verifier and health check, correlation ids, persisted
session registry, key-based secret redaction, operator administration with self-change and last-owner guards, per-project provider
grants, controlled open -> members transition. Limits and residual risks: `SECURITY_MODEL.md` section 11.

## 6f. Dashboard authentication gate and visibility-filtered read models (QA finding S1)
- **Gate:** no dashboard page, navigation entry or data is rendered for an unauthenticated visitor on any URL (`dashboard/app.py`). Only the
  sign-in form and one line of text are shown. A refresh or a new browser is a new session and needs a new sign-in; sign-out revokes the
  session server-side.
- **Visibility filtering in the service layer:** `StudioInsights.task_board`, `next_actions`, `workforce`, `project_agents`, `approvals` and
  `pending_approvals` take the caller's principal (required argument) and return only data of projects the caller may view; approvals are
  never listed to a signed-out caller. Before this, the Board, Overview/Scheduler "next actions", the Agents "current task" column and the
  Approvals page read through trusted, membership-blind services and showed members-only data to anyone (see `qa/SECURITY_REPORT.md`).
- **Demo data** is created members-only and owned by the operator who loads it; it is no longer readable when signed out.
- **Residual risk:** the service API keeps its documented anonymous mode (`principal=None` reads legacy `open` projects); the dashboard can no
  longer reach it, but direct callers can. Move legacy open projects to members-only. Trusted internal components still read across projects.
- **Audit events (pass 4):** `StudioInsights.audit_events(principal, ...)` returns only entries about projects the caller may view
  (the project is taken from `project_id`, or from the entity for `project`, `approval` and `task` entries, whose `project_id` column is
  empty); studio-wide entries are shown to signed-in callers, nothing to signed-out ones. The Overview "Recent audit events" and the
  Approvals "Audit trail" use it; the latter used to list every project's approval events.
- **Production-area reads (pass 4):** deliverables, release plans, quality gates, Unity records and recovery data are read through
  `orchestrator.reads(principal)` (`studio/scoped_reads.py`), which checks project visibility in the backend and raises `PermissionDenied`
  (audited) for anyone who cannot view the project, whatever id they pass. A test forbids dashboard views from calling the raw services.
  The raw services remain trusted internal components (writes are gated by `PolicyManager` as before).
- **Legacy open projects:** unchanged by design (documented rule 10i). Migration is explicit and never silent: Security and Access shows
  each open project with a recommended membership list, and "Make members-only" needs confirmation and records an audit event.
- Tests: `tests/security/test_anonymous_exposure.py`, `tests/security/test_insights_visibility.py`,
  `tests/integration/test_task_board_consistency.py`, `tests/browser/test_auth_and_board_browser.py`.

## 6g. Project access policy: new, legacy and migration (pass 5)
- **New projects are members-only.** Every production path that creates a project (`ProjectService.create_project`, demo data) makes it
  members-only and the creator its owner; a test forbids any other code from calling the low-level `TaskManager.create_project`.
- **Existing (legacy) `open` projects keep their policy** until an owner explicitly migrates them. Nothing migrates them silently: not a
  restart, not re-running the migrations, not signing in, not creating other projects (regression tests re-open the database twice).
- **Anonymous callers never read private data.** The dashboard shows only the sign-in form to a signed-out visitor; at the service layer
  `principal=None` can read legacy `open` projects only (documented rule 10i), never a members-only project.
- **Migration is explicit, owner-only, all-or-nothing, audited and reversible.** Security and Access lists each open project with a
  recommended member list; "Make members-only" needs confirmation (a dry run changes nothing and writes no audit entry). Only a project
  owner or the studio owner may do it; a viewer or approver is refused. The change adds the chosen members and switches the mode in one
  transaction (a failure rolls back and is recorded). It deletes and rewrites no data. An owner can switch back with `set_access_mode`;
  every mode change is an audited `project.access_mode_changed` event and the membership history is kept.
- Tests: `tests/security/test_legacy_project_policy.py`.

## 6h. Deliverable review: separation of duties (pass 5, found by a browser journey)
The human who wrote the current version of a deliverable, or who submitted it for review, **cannot approve it** while another eligible
reviewer exists (an active operator with `review_tasks` who, in a members-only project, holds a project role with the review capability).
This is the same rule approvals already had (rule 10j). The refusal is audited (`deliverable.self_approval_denied`). Requesting a revision or
rejecting your own work is allowed (it only makes the gate stricter). A one-person studio is not blocked: the approval is allowed and the
audit entry carries `self_reviewed: true`. Before this fix the author could approve their own deliverable, which defeated the review gate.
Tests: `tests/security/test_deliverable_separation_of_duties.py`; browser: `test_deliverable_review_flow_with_separate_reviewer`.

## 6i. Governed deletion and workspace reset
Deletion is enforced in `DeletionService` (backend), from a verified principal, never from the UI. Project delete needs project admin/owner
(legacy open projects: the studio owner); task, release plan and milestone delete need `operate` on the record's own project (derived from
the database, so forged ids cannot cross projects); the workspace reset is studio-owner only. Append-only history (ledger, approvals, memory
versions, comments, scheduler decisions, deliverable versions, audit log) is never deleted: a record it references is tombstoned (scrubbed and
hidden everywhere, access decisions treat it as nonexistent) instead. Every operation is a single transaction, needs a typed or ticked
confirmation and a reason, re-checks blockers inside the write lock, and is audited (`project.deleted`, `task.deleted`, `workspace.reset`,
`*.delete_refused`). The reset takes and verifies a backup first and verifies the final state before committing. Tests:
`tests/security/test_deletion.py` and `tests/browser/test_deletion_browser.py`. See `docs/DELETION.md`.
