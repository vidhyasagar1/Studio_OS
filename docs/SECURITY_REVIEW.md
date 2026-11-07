# Security Review (Prompt 1, before Phases 2-5)

Date: 2026-11-06. Method: baseline run of the full suite (336 passed, 1 skipped, 0 failed) followed by inspection of the
code paths behind each precondition; every row below cites the regression tests that reproduce the original attack.
**Verdict: no critical vulnerability blocked the work.** Real autonomous execution, external AI APIs, real financial
transactions and external publication were **not enabled** (and remain unimplemented or denied).

## Phase 1.1 preconditions
| # | Precondition | Status | Evidence |
|---|---|---|---|
| 1 | Human identity is not a name denylist | VERIFIED | signed `Principal` objects; `test_identity.py` (audit names rejected, forged/edited principals fail) |
| 2 | Approval requirement cannot be silently removed | VERIFIED | `update_task` rejects it; owner-only audited `set_approval_requirement`; DB triggers; boundary re-check - `test_gate_bypass.py` |
| 3 | Agent memory cannot claim human verification | VERIFIED | no caller-supplied trust/`source_type`; status derived from the principal - `test_memory.py`, `test_memory_ii.py` |
| 4 | `paid=False` cannot bypass budget controls | VERIFIED | parameter removed; ledger rules + triggers - `test_budget_controls.py` |
| 5 | Dashboard/HTML safely handles untrusted text | VERIFIED (headless) | one static CSS `unsafe_allow_html`; escaped/plain rendering; hostile-payload tests with a self-test - `test_html_injection.py`. **Not verified in a real browser** |
| 6 | Filesystem access limited to permitted roots | VERIFIED | `FileAccessPolicy`; traversal/UNC/ADS/junction tests; no existence oracle - `test_filesystem.py` |
| 7 | Git remote URLs do not expose credentials | VERIFIED | redaction in output, errors and logs; fsmonitor disabled - `test_git_redaction.py` |
| 8 | Execution timeouts do not allow uncontrolled background execution | **PARTIAL** | process-isolated handlers are killed and the kill is verified; **thread handlers cannot be killed** and report `may_still_be_running` (`test_timeouts.py`). Contained because no real AI execution exists and the only built-in handler is an instant template. Any future real handler must be registered process-isolated |
| 9 | Security documentation matches implemented protections | VERIFIED | `SECURITY.md` rewritten in Phase 1.1; acceptance tests check required phrases, env vars and API shape; updated again for Phases 2-5 |

## Review of what Phases 2-5 added
| Area | Finding | Status |
|---|---|---|
| Agent lifecycle | restoring capability needs a verified human; agents cannot touch lifecycle state; CAS prevents double claims | tested (`test_agent_workforce.py`) |
| Runtime/scheduler | agents cannot trigger execution or the scheduler; gated tasks need an approval requested for them; dedup; project-scoped | tested (`test_task_orchestration.py`) |
| Messaging | verified agent principals only; no state changes; project boundary; append-only | tested |
| Approvals | immutability and finality enforced by triggers; risk cannot be lowered; owner threshold | tested (`test_governance_ii.py`) |
| Budget | reservations/limits/revisions follow the same authority chain; rejections recorded; project must be active | tested |
| Memory | FTS query injection attempts do not error or leak; authoritative entries protected; isolation by query construction | tested (`test_memory_ii.py`) |
| Migrations | table rebuild with FK off is verified atomic; populated v6 -> v10 upgrade preserves data | tested (`test_migrations_upgrade.py`) |

## Open issues (not fixed; recorded honestly)
1. **In-process trust boundary** (unchanged): code in the process can read the signing key, mint agent/system principals or call
   `approvals.consume()` (consumption is unauthenticated).
2. **Policy engine is not yet the only gate**: `provider.use`, `project.modify`, `data.read_memory`, `filesystem.read`, `git.operate`,
   `unity.record_build`, `publishing.publish` and `external.*` are evaluate-only; their owning services enforce equivalent checks.
3. **Dangling executions** (mitigated): if an execution crashes after being scheduled, its `scheduled` row blocks scheduling
   that task. Recovery reports it and a verified human can close it with `ExecutionAdapter.abandon` (tested); it is never
   cleared automatically.
4. **`human_verified` can be assigned by raw SQL** (only rewrites are blocked).
5. **Thread handlers** remain unkillable (see precondition 8).
6. **Dashboard** gaps: no UI for reservations, category limits, messaging, scheduler or director; therefore no new browser-side attack
   surface was added, but the new features are only usable from code/CLI.
7. **No coverage measurement** (tooling cannot be installed).

## Scope not reviewed
No penetration test, dependency vulnerability scan, secret-scanning service or browser-based XSS test was run. The only
automated secret check is the acceptance test's pattern scan.

# Review 3: continuation (policy centralization, project access, browser)

## Findings and fixes
| # | Finding | Severity | Status |
|---|---|---|---|
| 1 | `UnityRecords`, memory import and `unity_validate/inspect` resolved user paths with `fs.resolve` directly, bypassing policy | medium | fixed: one door (`PolicyManager.resolve_path`); a test fails on any new direct caller |
| 2 | Provider availability was checked inside the adapter, not by the policy engine | low | fixed: `provider.use` enforced and audited |
| 3 | `unity.record_build`, `ingest_test_results`, `set_project_status`, asset changes and deliverables accepted plain-name actors | medium | fixed: verified principal required; policy + membership |
| 4 | The `filesystem.read` rule allowed agents and swallowed any exception | medium | fixed: agents refused, only `StudioOSError` becomes a denial |
| 5 | `GitInspector` had its own allowlist but no policy decision and no principal | low | fixed (`bind(policy, principal)`); unbound use remains for in-process infrastructure |
| 6 | Any operator could act on any project | medium | fixed for the services listed in `GOVERNANCE.md`: per-project roles; new projects members-only |
| 7 | A failed Unity run row could be edited to "succeeded" with raw SQL | medium | fixed in migration 011 (immutable evidence triggers) |
| 8 | Dashboard listened on all interfaces | high | fixed earlier; now also verified from a real browser harness (non-loopback addresses refuse connections) |
| 9 | Dead policy rule `production.execute_local` implied an enforcement that did not exist | info | removed |

## Verified in a real browser (headless Chrome over DevTools; opt-in `tests/browser`)
Navigation, sign-in failure/success/sign-out, fresh session after reload, viewer read-only, members-only project isolation, five hostile
payloads inert (no script execution, no title hijack, no live elements, no dialogs), form validation error, localhost-only binding.
Not verified: other browsers, mobile, visual/accessibility quality, long-lived sessions, concurrent users, TLS (none exists).

## Remaining risks
1. **Centralized enforcement is incomplete**: approvals, agent lifecycle, memory writes/verification, task review transitions, execution
   attestation, workflow run controls, operator management and settings rely on service-local checks (listed in `GOVERNANCE.md`).
2. `open` (legacy) projects still allow any operator with the global permission; `TaskManager` task operations were not project-aware (fixed in Review 4 for members-only projects).
3. `memory.retrieve` only enforces membership when the caller passes its principal; in-process callers may omit it.
4. In-process trust boundary, unencrypted SQLite, local passphrase authentication only (unchanged).
5. Real Unity 2022.3 was never run; the runner, parsers and log markers are verified against synthetic data and a stand-in editor.
6. No real AI provider exists; the activation gate is an interface that refuses.

# Review 4: pre-commit review and task isolation
**Finding:** before this pass `TaskManager` was not project-aware: any verified operator (and any string actor) could read or mutate any
task of any project by id, and agents could touch tasks assigned to other agents. **Fixed at the service boundary**
(`TaskManager._authorize`), not in the dashboard:
- every mutating operation (create/update/priority/result/submit/assign/reassign/transition/dependencies/comment/deliverable/archive/delete/
  refresh/approval-requirement) verifies the principal, and in a **members-only** project also requires the global permission (humans)
  and the project role capability; review outcomes need the project `review` capability + `review_tasks`; dependency changes and
  assignment need `operate`; approval-requirement changes need project `admin` + `change_governance`;
- plain-string and missing actors are refused in members-only projects (the internal `refresh` default is now a system principal;
  delegation submits the sub-task as a system principal);
- an **agent** principal may only touch tasks assigned to itself, in members-only AND open projects;
- dependencies across projects are refused and audited; denials are audited (`project.access_denied`, `task.access_denied`);
- reads (`get_task, list_tasks, search, history, comments, deliverables, readiness, dependency_graph, waiting_approval`) are enforced
  **when a principal is passed** (the dashboard now always passes the signed-in one, and its all-projects task list no longer shows
  members-only tasks to non-members or signed-out visitors).
**Not fixed (remaining risks):**
1. Reads **without** a principal are trusted in-process infrastructure and are not checked (runtime, scheduler, workflows, the
   scheduler/director/memory reads documented earlier).
2. Legacy `open` projects keep global-permission-only behaviour **and still accept plain-string actors**; only the agent own-task rule applies.
3. `TaskManager` enforces through `ProjectAccess` directly, not through `PolicyManager` rules, so this is *not* centralization.
4. Other services are still not project-aware (see the inventory in `GOVERNANCE.md`).
5. Untracked `check.bat` and `requirement.bat` (environment-check scripts, predate this work, no secrets) are not part of the app: decide
   whether to commit them.

- **Backup first:** `data/studioos.db` existed (479,232 bytes; no operators, projects or tasks: it was created empty by an earlier health
  check run against the default path). Backed up with SQLite's backup API (source opened read-only) to
  `data/backups/studioos_precommit_20261106_144502.db` (git-ignored): 479,232 bytes, `integrity_check` ok, 0 FK violations, schema 012.
  The original was not modified (size and timestamp unchanged; integrity ok after all test runs).
- **Results:** full suite `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="src;." .venv\Scripts\python.exe -m pytest -q -p no:cacheprovider -rs` ->
  **674 passed, 10 skipped, 0 failed** (6m29s); skips = 8 opt-in browser tests + 2 symlink tests. Browser suite (`STUDIOOS_BROWSER_TESTS=1`,
  Chrome 156.0.8078.81) -> **8 passed**. New tests: 18 in `tests/security/test_task_isolation.py`, 1 in `test_dashboard_continuation.py`.
  Disabling `TaskManager._authorize` makes 14 of the 18 isolation tests fail (the other 4 are positive-path tests), so the tests do detect a bypass.

# Review 5: Phase 9 (security, governance and operational readiness)
Method: audit of the code first (`PHASE_9_INITIAL_AUDIT.md`), then regression tests that demonstrate each denied operation before a
boundary is called fixed. Full table with evidence: `PHASE_9_IMPLEMENTATION_REPORT.md` sections 3-5.

## Fixed (each with a regression test)
Workflow run controls were unauthenticated; requesters could approve their own requests; human-name strings were accepted as approval
requesters; `lifecycle.transition(trusted=True)` was a caller-controlled bypass; `principal=None` meant "unrestricted" for tasks,
memory, scheduler preview and director plans; project memory was readable/writable across projects; project-bound approvals were
decidable without membership; reports aggregated every project for any caller; the studio-owner shortcut applied to every admin-class
capability (gates, execution mode, provider grants); `resume` could leave partial progress; secrets stored under credential-like KEYS
were written to the audit log in clear (found by the new tests); money was compared with float epsilons; the audit log had no
tamper evidence or correlation id; operator administration lacked re-enable, inspection, session control and self-change guards.

## Remaining risks
In-process trust boundary; unencrypted SQLite/backups, local passphrase authentication, no TLS; legacy `open` projects until an
administrator transitions them (plain-string actors still accepted there); agent lifecycle, attestation/verification, operator/settings
administration and definition registration are service-local rather than central; audit truncation and pre-013 rows are outside the hash
chain; money columns are `REAL` (guarded, exact arithmetic); `verify_chain` cost is linear in log size; Unity validated on a minimal probe
project only; no real AI provider. See `SECURITY_MODEL.md` section 11.


## Final campaign review (WP1-WP12)
Method: each work package was designed against `SECURITY_MODEL.md`, implemented with a denial test per new action, then attacked by tests and
measurements. Findings that changed the code:
| Finding | Severity | Fix | Test |
|---|---|---|---|
| A missing principal was treated as trusted system authority in several service paths | High | `principal=None` is anonymous; trusted components use named infrastructure views | `test_phase9_authorization.py`, `test_wp2_studio_actions.py` |
| Operator reads and a dead policy rule were unaudited / unauthorized | Medium | studio actions with default deny and audit | `test_wp2_studio_actions.py`, inventory drift test |
| Audit truncation of the newest rows and forged checkpoints undetectable | Medium | boundary, HMAC checkpoints (key outside the DB), anchors | `test_wp3_audit_integrity.py` |
| Money stored as REAL | Medium | integer minor units, verified migration, per-currency precision | `test_wp5_minor_units.py` |
| A JPY approval failed on a `1000.0` threshold (decimal check) | Low | exact decimal comparison | `test_wp5_minor_units.py` |
| Same-second restore name collision; error hidden by a closed connection; retention ordering within a second | Low | random suffix; tolerant logging; microsecond timestamps | `test_wp6_backup.py` |
| Failing Unity tests recorded only as "exit code 2"; a build could pass every check yet crash | Medium | read the NUnit result on exit 2; warn on behaviour/file-name mismatch | `test_verification_unity.py`, real run |
| Quadratic regex: a 10 MB crafted Unity log stalled ingestion for ~170 s | High (DoS) | anchored, bounded token | `test_wp12_reliability.py` |
| Shared SQLite connection not thread-safe (`InterfaceError`, spurious sign-in failures under concurrent sessions) | High | every call under the connection lock, fully fetched results | `test_wp12_reliability.py` |
Tested and held: provider keys never appear in the audit log, usage rows or any table; external providers refuse without the full chain of
conditions; a two-connection race cannot overspend a budget; a hard-killed writer leaves the database and audit chain intact; hostile text
is inert on every dashboard page for every role; `stop.bat` never kills a process it did not start.
Residual risks: `SECURITY_MODEL.md` section 11. Not reviewed: any code outside this repository (Streamlit, SQLite, Unity, Windows DPAPI).
