# Phase 9 initial audit (security, governance, operational readiness)

Starting point: branch `develop`, commit `9a17378` (pushed; local == `origin/develop`), schema version 12 (migrations 001-012, none edited
after being applied). Method: static reading of the source and migrations plus tests on **isolated temporary databases**. No application
module that initializes the default database was imported during this audit.

## 0. State at the start
| Item | Value |
|---|---|
| Test baseline (exact command in `TESTING.md`) | **674 passed, 10 skipped, 0 failed** (6m54s); skips = 8 opt-in browser tests + 2 symlink tests |
| Development database | `data/studioos.db` 585,728 bytes, last written 15:46:43 on 2026-11-06 (startup registration of 14 agent definitions + 31 audit rows from an earlier import sweep; no operators, projects or tasks). Not tracked, not staged. |
| Backups | `data/backups/studioos_precommit_20261106_144502.db` (479,232 bytes, untouched) and `studioos_postimport_20261106_155930.db` (585,728 bytes); both git-ignored |
| Real Unity | Unity Hub and Editor `2022.3.28f1` are installed on this machine (see section 8); no test project exists in the repository |
| Untracked, not part of the app | `check.bat`, `requirement.bat` |

## 1. Existing security controls (verified by tests, not re-derived here)
* Signed HMAC `Principal` (per-process key, so sessions end on restart), session expiry, forged/expired/signed-out principals refused,
  disabled or re-roled operators invalidated on the next call, 5-attempt lockout for 15 minutes, generic auth errors, reserved agent names.
* `identity.require_human(principal, Permission.X)` is the human gate; agent and system principals hold no operator permission.
* `PolicyManager`: default-deny table of 27 rules, audited decisions, project capability check (`PROJECT_CAPS`) after the rule, one door for
  user paths (`resolve_path`).
* `ProjectAccess` (migration 012): `open`/`members`, five roles, audited membership with append-only history, last-owner protection,
  studio-owner administration without implicit rights, agents scoped to open assigned tasks.
* `TaskManager._authorize`: every mutating operation + reads that receive a principal (members-only projects), agent own-task rule.
* Production, Unity, recovery, release, provider-activation, scheduler/director run controls: policy `production.*` / `unity.*` gates.
* Append-only audit log (DB triggers), redaction of details, `uid` per event; append-only budget ledger, scoped single-use approvals.
* Dashboard bound to localhost; one `unsafe_allow_html` (static CSS); hostile-payload tests; opt-in real-browser tests (8).

## 2. Incomplete controls and authorization bypass possibilities (found by reading the code)
| # | Finding | Evidence | Severity | Planned fix |
|---|---|---|---|---|
| A1 | **Workflow run controls have no authorization.** `start/pause/resume/cancel/switch_mode/begin_stage/fail_stage/retry_stage/recover` take `actor: str`; any caller can switch a run's execution mode or cancel it with an arbitrary name; only the task effects are checked (members-only) by `TaskManager` | `workflows/workflow_engine.py:184-300` (no `require_human`, `access` or `policy`) | high | verified principal + project capability for every control; system principal for infrastructure |
| A2 | **Self-approval is possible.** `ApprovalManager.decide` never compares requester and decider | `governance/approval_manager.py:140-163` | high | separation of duties (with an audited sole-approver exception so a one-person studio is not locked out) |
| A3 | Approval requests accept a plain-string `requested_by` | `approval_manager.py:84-101` | medium | verified principal required for human requesters; agent/system principals keep their names |
| A4 | **`lifecycle.transition(..., trusted=True)`** is a public caller-controlled bypass parameter (CLAUDE.md rule 1 forbids such parameters) | `agents/lifecycle.py:61,75`; used by `registry.py:104` | medium | replace with a verified SYSTEM principal |
| A5 | **`principal=None` means three different things**: anonymous (insights), trusted infrastructure (TaskManager reads, scheduler/director) or unrestricted (memory `get/list/search`) | `studio/insights.py`, `tasks/task_manager.py`, `memory/memory_manager.py` | high | `None` is denied for members-only projects; infrastructure uses an explicit verified system principal |
| A6 | Memory `get/list/search/get_version` take no principal; memory writes (`create/update/review/verify/supersede/conflicts`) check global permission and trust but **not project membership**, so any operator can read/write project memory of a members-only project | `memory/memory_manager.py` (no `access`/`policy` outside `retrieve`/import) | high | project capability on every memory operation |
| A7 | Approval decisions are not project-aware (an approval carries `project_id`) | `approval_manager.py` | medium | project `review` capability for the approval's project |
| A8 | Agent lifecycle (activate/pause/disable/restore), execution attestation/verification, report generation, settings: global permission only | `agents/lifecycle.py`, `agents/execution_adapter.py`, `studio/report_manager.py` | medium | explicit `PolicyManager` rules + project awareness where a project is involved |
| A9 | **Money is stored and compared as floating point** (`REAL` columns, `float(...)`, `1e-9` epsilon) | `009_governance_ii.sql:26,86`, `budget_manager.py:45-109`, `approval_manager.py:198` | high | migration to integer minor units + `Decimal` in code |
| A10 | Audit log has no correlation id and no tamper evidence beyond the triggers (a database owner can drop the triggers and edit rows undetected); no structured resource/decision/reason columns (they live in `details`) | `001_core.sql:67-85`, `audit_manager.py` | medium | migration 013: `correlation_id`, hash chain, verification routine, health check |
| A11 | Operator administration is minimal: no re-enable, no operator/permission inspector, no session inventory, no self-change guard; sign-out revocation is an in-memory set | `core/identity.py:207-300` | medium | extend `IdentityService`; persisted session registry |
| A12 | No security, operator-management, governance or health dashboards (the Projects page has membership; Settings has a health table) | `dashboard/views/` | medium | new pages backed by a service, backend-enforced |
| A13 | Open (legacy) projects: global permission only, string actors accepted in `TaskManager` | documented in `GOVERNANCE.md` | by design (compatibility) | controlled, audited transition (admin action + migration report), warnings stay |
| A14 | `docs/ARCHITECTURE.md` and `HANDOVER.md` carried stale paths/ranges | fixed before this phase | low | done |

Non-findings worth recording: no raw `INSERT INTO audit_log` outside `AuditManager`; no committed secrets; no tracked databases;
no duplicate or edited migrations; `TaskManager` reads that receive a principal are enforced.

## 3. Project isolation gaps (summary)
Isolated (members-only projects): task operations, production/deliverables/gates/release/recovery, Unity, budget spend/reserve/budget-change,
scheduler/director run controls, project membership, project status. **Not isolated yet:** workflow run controls (A1), memory (A6),
approval decisions (A7), `principal=None` reads (A5), agent lifecycle/attestation (A8), reports.

## 4. Migration risks
* Migration 013 (planned) adds audit columns (`ALTER TABLE ... ADD COLUMN`, allowed with the append-only triggers) and rebuilds the money
  tables (needs the `-- migration: foreign_keys=off` header and a `foreign_key_check`, like 009). Existing rows are tiny in the development
  database (no projects) but must be preserved for real users: amounts are converted with `CAST(ROUND(amount * 100) AS INTEGER)`.
* The hash chain cannot be back-filled onto existing rows (the append-only trigger blocks `UPDATE`); the chain is anchored at the first row
  written after the migration and the verifier reports the anchor explicitly.
* The set-based migration runner applies a late-added lower-numbered file, but numbering stays strictly increasing.
* Tests never touch `data/studioos.db`; the upgrade tests build populated schema-N databases in `tmp_path`.

## 5. Technical debt
`float` money in the public API (`BudgetSummary` etc.), string actors in `WorkflowEngine`, three meanings of `None`, test suite ~7 minutes
(scrypt and Streamlit tests), CRLF working copies with `text=auto`, dashboard pages that call several services directly.

## 6. Required implementation order (dependencies first)
1. Shared authorization helper (`ProjectAccess.authorize`) + explicit infrastructure principal; `None` semantics (A5) - everything else builds on it.
2. Workflow engine (A1), memory (A6), approvals (A2, A3, A7), lifecycle (A4, A8) enforced through `PolicyManager` rules; inventory test.
3. Operator administration and session registry (A11).
4. Migration 013: audit chain + correlation id (A10), money in minor units (A9).
5. Security/operator/governance/health dashboards (A12) over a backend `SecurityInsights` service.
6. Recovery/provider-readiness/Unity/performance verification and documentation.
Each step lands with its regression tests before the next starts.

## 7. Policy enforcement target
`docs/GOVERNANCE.md` keeps the per-operation inventory; a test will fail if a rule exists without a test reference or if a sensitive public
method named in the inventory stops calling `PolicyManager`.

## 8. Unity and providers (inspection only)
Unity Hub and `Editor\2022.3.28f1` exist; Unity execution stays disabled until explicitly configured. Nothing was launched in this audit.
No real AI provider client exists; activation still always refuses.
