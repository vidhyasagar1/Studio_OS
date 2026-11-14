# Changelog

## 0.6.0 - final completion campaign (schema 16 -> 20)
- WP2 central authorization: studio actions (operators, agent lifecycle, settings, workflow definitions, audit), generated inventory with a drift test.
- WP3 audit integrity: boundary table, HMAC checkpoints (key outside the DB), exported anchors, gap and truncation detection (schema 17).
- WP4 legacy project transition: impact inventory, recommendations, atomic confirmed transition, failure audit.
- WP5 integer minor-unit money with per-currency precision and a verified migration (schema 18).
- WP6 encrypted, verified backups (Windows DPAPI), guarded restore, retention (`backup.*` actions, CLI, scripts).
- WP7 Anthropic, OpenAI and local-model clients behind owner-approved, bounded activation and a per-call gate; mock-tested only (schema 19).
- WP8 real Unity validation on a disposable game; failed-test counts and names recorded; MonoBehaviour file-name warning.
- WP9 structured objectives, persisted human-approved plans, AI-assisted proposals (local providers), outcome-based branching with bounded rework, checkpoints (schema 20).
- WP10 dashboard completion and a role matrix over every page. WP11 start/stop/status/backup/restore scripts and INSTALLATION.md.
- WP12 fixes: quadratic compiler-log regex (170 s -> 0.3 s) and a thread-unsafe shared SQLite connection; race and hard-kill tests.

## 0.5.0 - Phase 9: security, governance and operational readiness
- Central default-deny table of 23 project actions (`PolicyManager.authorize`) used by tasks, workflows, memory, approvals and reports; fine-grained capability matrix.
- `principal=None` is anonymous; trusted components use infrastructure views (`core/infrastructure.py`).
- Workflow run controls, memory and project-bound approvals are authorized and project-isolated; separation of duties and verified requesters for approvals; the `trusted` lifecycle bypass was removed.
- Migration 013: audit hash chain, correlation ids, persisted session registry. Migration 014: money guards (exact minor-unit arithmetic in code). Migration 015: project provider permissions. Migration 016: audit query indexes.
- Operator administration: re-enable, permission inspector, session inventory and revocation, self-change guards. Key-based secret redaction for audit details and logs.
- Dashboard: Security and Access, Governance Overview, System Health; grouped, expanded navigation (14 pages).
- Controlled open -> members transition; atomic recovery `resume`; provider capabilities/health/cost/retry interfaces (nothing activated).
- Real Unity 2022.3.28f1 validated on a minimal probe project (documented limits).
- Studio-owner shortcut narrowed to membership administration.

## 0.4.0 - Production integration completion and governance hardening
- Task isolation: `TaskManager` authorizes every mutating operation (verified principal, project role in members-only projects, agent own-task rule) and enforces reads when given a principal; `refresh` defaults to a system principal; dashboard task pages pass the signed-in principal.
- Migration 012: `project_members`, `project_member_events`, `projects.access_mode`; migration 011 gained immutable/undeletable finished Unity runs.
- Per-project roles and `ProjectAccess`; policy rules gained project capabilities; `production.*` gates; paths only via `PolicyManager.resolve_path`;
  `provider.use`, `git.operate`, `unity.record_build`, `project.modify`, `data.read_memory` now enforced (inventory in `GOVERNANCE.md`).
- Scheduler and Studio Director dashboard page; Memory page (search, history, provenance, conflicts, supersede); project access UI.
- Recovery: checkpoint validation, partial-work detection, failed-task inspection, resume, restart recovery for Unity runs.
- Unity: build-configuration and asset validation, diagnostic classification, failure markers, failing-test details, editor allowlist, tasks required.
- Provider activation gate (always refuses; no client). Opt-in real-browser tests (`tests/browser`). Dashboard now bound to localhost.
- Breaking: string identities are refused by `set_project_status`, `record_build`, `ingest_test_results`, asset operations and deliverables;
  `unity_validate/unity_inspect` need a principal; Unity runs need a task.

## 0.3.0 - Phases 6-8 (uncommitted)
- Migration 011 (11 tables, 7 triggers): milestones, Unity registry/assets/runs, deliverables (versions, reviews), quality gates,
  release plans, failure records, checkpoints; project profile and execution mode.
- New: `production/*`, `integrations/unity/{registry,csharp,runner}.py`, `studio/{projects,insights}.py`, `RPG_STUDIO_PIPELINE`
  (35 stages), scheduler mode gate and `autonomous_tick`, Director context/cost/collaboration/report, policy rules
  `unity.execute` and `release.*`.
- Dashboard: ten pages (new Production and Unity, Reports and Settings; Overview, Projects, Workforce, Tasks, Workflows, Budget extended).
- Settings: `STUDIOOS_STUDIO_NAME`, `STUDIOOS_UNITY_EXECUTION_ENABLED`, `STUDIOOS_UNITY_EDITOR_PATH`, `STUDIOOS_UNITY_RUN_TIMEOUT`.
- Behaviour change: unattended (system principal) scheduler runs now require a `bounded_local` project; `planning_only` blocks execution.

## 0.2.0 - 2026-11-06 (Prompt 1: Phases 2-5, uncommitted on `develop`)
- **Phase 2 workforce:** agent lifecycle (6 states, authority-checked, CAS, history), definition versions, richer definition
  schema (capabilities, required context, quality requirements), `AgentRuntime` (context, versioned prompt, output validation,
  health), provider statuses (+ `local_model` slot), agent messaging and delegation, restart recovery. Migration 007.
- **Phase 3 orchestration:** task comments, deliverable references, archive, reassign, readiness/graph data, waiting-approval view;
  conditional workflow stages, persisted workflow versions, `GAME_PRODUCTION` workflow, restart recovery; sequential `Scheduler`
  with recorded decisions; rule-based `StudioDirectorService`; `ExecutionAdapter.abandon`. Migration 008.
- **Phase 4 governance:** 4 new approval categories, risk/evidence/required authority, owner threshold, immutable approvals;
  reservations, category limits, approved budget revisions, 10 new expense categories, budget report; central default-deny
  `PolicyManager`; audit `project_id`/`result`. Migration 009 (table rebuild with FK-off mode).
- **Phase 5 memory:** 5 verification statuses, review/verify/supersede, protected authoritative entries, FTS5 retrieval, filters,
  review/expiry, persisted conflicts with report/resolve/dismiss, embeddings interface. Migration 010.
- 34 tables, 44 triggers, migrations 007-010; many new tests (see `docs/TESTING.md`).
- Fixed along the way: messaging audit lacked project id; provenance key naming; `WorkflowRun` model lacked new columns.

## 0.1.1 - 2026-11-06 (Phase 1.1 governance hardening, uncommitted on `develop`)
- **Identity:** `IdentityService` (operators, scrypt, lockout, signed principals, roles); all human-only operations now
  require a verified principal. Migration `006_hardening.sql`.
- **Approval gates:** removed `approval_category` from `update_task`; owner-only audited `set_approval_requirement`;
  boundary re-check; approval revocation; DB triggers.
- **Memory:** trust derived from the principal; `verify` needs `verify_memory`; immutable version history.
- **Finance:** removed `paid=False`; allocations, scoped spend approvals, append-only ledger, rejection records, usage records.
- **Dashboard:** no untrusted `unsafe_allow_html`; sign-in; package renamed `views`; revoke/gate/budget UI.
- **Files/Git/timeouts:** `FileAccessPolicy`; Git credential redaction; process-isolated handlers; honest timeout reporting.
- Also fixed: path-policy existence oracle; reserved-name matching; authorize-before-lookup in the execution adapter;
  Streamlit legacy-pages crash after widget interaction.
- Docs, `.env.example`, tests (see PROJECT_STATUS for counts).

## 0.1.0 - 2026-11-06 (Phase 1, uncommitted on `develop`)
- M0/M1 Core: settings, JSON logging with redaction, SQLite with transactions, versioned migrations (5), health checks, backup, CLI.
- M2 Workforce: 14 validated agent definitions (YAML + instructions), registry, permission validation, base agent, execution adapter.
- M3 Tasks: 11-state machine, dependencies with cycle detection, history, search/filter, validation, destructive-delete gate.
- M4 Workflows: `RPG_GAME_PRODUCTION` (13 stages), runs with retry/recovery/pause/resume/cancel, planning-only mode, event history.
- M5 Governance: approvals (human-only, expiring, single-use), budget, append-only audit, git/policy classification.
- M6 Memory: studio/project/agent scopes, versions, provenance, isolation, conflicts, verification.
- M7 Dashboard: 10 dark-themed pages on real data; demo data labelled.
- M8 Tests + docs + Windows scripts; provider architecture; Unity/Git/Steam foundations.
- Replaced the earlier prototype layout (initial scaffold of this session) with the structure described in ARCHITECTURE.md.

## Governed deletion and workspace reset
Added `DeletionService`, migration 021 (`deleted_at`/`deleted_by` on projects and tasks), delete dialogs, the owner-only workspace reset with
a verified backup, and `docs/DELETION.md`. New policy keys: `project.delete`, `task.remove`, `release.remove_plan`, `milestone.remove`,
`workspace.reset`.
