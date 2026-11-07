# Architecture

Modular monolith. One SQLite database, one process, composition root = `StudioOrchestrator`.

```
Dashboard (Streamlit, sign-in)  /  CLI (studio/main.py, operator auth)
                    |
            StudioOrchestrator ──── EventManager (in-process pub/sub)
                    |            start-up: bootstrap() + recover_after_restart()
   IdentityService (operators, signed Principals)   FileAccessPolicy (path allowlists)   PolicyManager (default deny)
                    |
 ┌─────────┬────────┴────────┬──────────────┬─────────────┬──────────────┬─────────────────────┐
 agents    tasks             workflows      governance    memory         studio                integrations
 registry  task_manager      registry       approvals     memory_manager scheduler (sequential) unity / git / steam
 lifecycle dependency_mgr    engine         budget        embeddings     director (rule-based)
 runtime   validator         (versions,     audit         (interface)    reports, events
 messaging                    runs, recovery) policy
 adapter
                    |                          providers: deterministic (thread | process) | claude_assisted | external_api (legacy, always refuses)
        core: config · database(transaction, thread-safe connection) · migrations(FK-off mode) · models · identity | local_model (loopback only)
              fs_policy · permissions · exceptions · logging · health · money · encryption · backup_service     | anthropic / openai (off by default, gated)
                    |
        SQLite (database/migrations/001..020, 88 triggers enforce key invariants, FTS5 memory index)
```

## Trust boundary
A governed operation takes a **`Principal`** issued by `IdentityService` (humans after passphrase authentication;
agents/system by trusted infrastructure) and HMAC-signed; services call `identity.require_human(principal, permission)`. Plain
strings are only unverified audit labels. Authority is read from the operator's current database role at call time. Database
triggers independently enforce approval gates, approval immutability, budget allocations and append-only history. Limits are
in `SECURITY.md` section 7 (notably: code inside the process can read the signing key).

## Layers (Phase 2-5)
* **Workforce:** definitions -> lifecycle (authority-checked, CAS) -> runtime (context, versioned prompt, validation) ->
  provider (status-gated) -> adapter (persistence, audit). Messaging records agent-to-agent traffic; delegation goes through
  the task manager. See `AGENT_WORKFORCE.md`.
* **Orchestration:** tasks (history, comments, deliverables, archive, readiness) -> workflows (versions, conditional stages,
  retry/recovery) -> scheduler (eligibility, dedup, decisions) -> Studio Director (planning/monitoring). See
  `TASK_MANAGEMENT.md`, `WORKFLOW_ENGINE.md`.
* **Governance:** approvals (risk, evidence, thresholds, revocation, immutability) + policy engine + budget ledger + audit
  (project, result). See `GOVERNANCE.md`, `BUDGET_MANAGEMENT.md`.
* **Memory:** scopes + verification ladder + FTS5 retrieval + persisted conflicts. See `STUDIO_MEMORY.md`.

## Phases 6-8 layers
* **production/** `deliverables.py` (versioned, reviewed), `quality.py` (measurable gates), `release.py` (Steam release
  preparation, never publishes), `recovery.py` (failure classes, bounded retries, checkpoints, stalled tasks).
* **integrations/unity/** `registry.py` (project registry + asset manifest), `csharp.py` (basic regex inventory),
  `runner.py` (bounded batch-mode execution, disabled by default).
* **studio/** `projects.py` (profile, milestones, execution modes), `insights.py` (read-only dashboard aggregations).
* **dashboard/views/** ten navigation pages that call these services; no business rules in pages.
See `FINAL_SYSTEM_ARCHITECTURE.md`.

## Database (56 tables)
Money is stored as INTEGER minor units (`amount_minor`, `max_amount_minor`, `approved_budget_minor`); precision per currency lives in
`currency_exponents` (mirrors `core/money.py`); `money_migration_log` records the migration-018 conversion totals.
`agent_lifecycle_events`, `agent_messages`, `agent_versions`, `agents`, `approvals`, `audit_log`, `budget_allocations`,
`budget_category_limits`, `budget_entries`, `budget_rejections`, `budget_reservations`, `executions`, `governance_unlock`,
`memory_conflicts`, `memory_entries`, `memory_fts`, `memory_verification_events`, `memory_versions`, `operators`, `projects`,
`scheduler_decisions`, `schema_migrations`, `task_comments`, `task_deliverables`, `task_dependencies`, `task_history`,
`tasks`, `unity_builds`, `unity_test_runs`, `usage_records`, `workflow_definitions`, `workflow_events`,
`workflow_run_stages`, `workflow_runs`; Phases 6-8 (migration 011): `checkpoints`, `deliverable_reviews`,
`deliverable_versions`, `deliverables`, `project_assets`, `project_milestones`, `quality_gates`, `release_plans`,
`task_failures`, `unity_projects`, `unity_runs`; migration 012: `project_members`, `project_member_events`; migration 013: `operator_sessions`; migration 014 adds money guards (triggers only); migration 015: `project_provider_permissions`; migration 016 re-indexes audit queries; migration 017: `audit_chain_boundary`, `audit_checkpoints`; migration 018: `currency_exponents`, `money_migration_log`; migration 019: `provider_activations`; migration 020: `director_plans`, `workflow_stage_outcomes` (details in `DATABASE.md`, `FINAL_SYSTEM_ARCHITECTURE.md`).

## Deviations from the originally requested structure (and why)
| Requested | Actual | Reason |
|---|---|---|
| top-level `core/ studio/ ...` packages | `src/studioos/...` | src layout avoids name clashes with data dirs (`agents/`, `memory/`, `projects/`) |
| `agents/<id>/` | `agents/<id>/profile.yaml` + `instructions.md` | one folder per role keeps the long instruction text beside its definition |
| `dashboard/pages/` | `dashboard/views/` with `st.navigation` | Streamlit's legacy `pages/` auto-discovery crashes the app after any widget interaction |
| `core/` file list | added `identity.py`, `fs_policy.py`, `health.py` | identity/path policy and health belong with core infra |
| `workflows/definitions/` | `src/studioos/workflows/definitions/*.yaml` | shipped with code |
| separate `integrations` modules | `unity/project.py`, `unity/records.py`, `git/`, `steam/` | read-only inspection vs DB records |
| Studio Director as a separate package | `studio/director.py` | it composes services owned by `studio/` |

## Security architecture (Phase 9)
Authorization layers, in order: global permission (`identity.require_human`) -> `PolicyManager` (26 domain rules via `enforce`, 23 project
actions via `authorize`) -> `ProjectAccess` roles/capabilities -> agent own-task rule -> approvals/budget. `principal=None` is an
anonymous caller; trusted components use `for_component(name)` views (`core/infrastructure.py`). The audit log is hash-chained and carries
a correlation id (migration 013); sessions are persisted for revocation and inventory. Read models for the Security, Governance and
Health pages live in `studio/security_insights.py`. Full description: `SECURITY_MODEL.md`; roles and actions: `PROJECT_PERMISSION_MATRIX.md`.


## Added in the final campaign
* **core/** `money.py` (exact integer minor units per currency), `encryption.py` (Windows DPAPI behind `EncryptionProvider`), `backup_service.py`
  (encrypted verified backups, guarded restore), a thread-safe `StudioConnection` (`database.py`).
* **providers/** `http_chat.py` (shared client: host allow-list, no redirects, bounded, secret-scrubbing, fail-closed gate), `anthropic_client.py`,
  `openai_client.py`, `local_model.py`; `activation.py` (readiness, owner activation, per-call gate).
* **governance/** `policy_manager.py` (project actions, studio actions, domain rules), `inventory.py` (generated authorization inventory).
* **studio/** `director.py` (structured objectives, persisted plans, AI-assisted proposals, parallel analysis), `ops.py` (background dashboard process control).
* **workflows/** outcome rules, `record_outcome`, checkpoints. **integrations/unity/** inspection warnings for behaviour/file-name mismatches.
* **dashboard/views/** `_director_plans.py`, `_run_outcomes.py`, `_budget_controls.py`, `_backups.py`, `_messages.py`.
