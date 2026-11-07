# Database

SQLite, one file (`data/studioos.db`, git-ignored, unencrypted). Connections run in autocommit mode with
`foreign_keys=ON`, `busy_timeout=5000` and WAL (file databases); every write goes through `transaction()` (BEGIN IMMEDIATE,
nested SAVEPOINTs, a per-connection lock). Timestamps are UTC ISO-8601 text. `uid` columns hold random unique ids.

## Migrations (`database/migrations/NNN_name.sql`, applied in order, each all-or-nothing)
| # | File | Adds |
|---|---|---|
| 001 | core | agents, projects, tasks, task_dependencies, task_history, audit_log (append-only) |
| 002 | governance | approvals, budget_entries |
| 003 | workflow_execution | workflow_runs, workflow_run_stages, workflow_events, executions |
| 004 | memory | memory_entries, memory_versions |
| 005 | unity | unity_builds, unity_test_runs |
| 006 | hardening | operators, protected approval gates, approval decider guard, allocations/rejections/usage, append-only ledger |
| 007 | workforce | agent lifecycle (`lifecycle_state`, `health`, `last_error`), agent_lifecycle_events, agent_versions, agent_messages, execution contract columns |
| 008 | orchestration | task archive columns, task_comments, task_deliverables, workflow `parameters`/`workflow_version`, workflow_definitions, scheduler_decisions |
| 009 | governance_ii | **rebuilds** `approvals` and `budget_entries` (category CHECK removed; risk/evidence/required_permission; reservation link), immutable approval triggers, budget_reservations, budget_category_limits, audit `project_id`/`result` |
| 010 | memory_ii | verification statuses, supersession, expiry/review, related work, memory_verification_events, memory_conflicts, FTS5 index + sync triggers |

`PRAGMA user_version` equals the latest applied number (10) and `schema_migrations` lists each applied file. Never edit an
applied migration; add a new numbered file. `migrate()` applies pending files on every start (`init_db`).

**Foreign-key-off migrations.** SQLite cannot alter some constraints, so a file whose first line is
`-- migration: foreign_keys=off` is run with foreign keys disabled (outside the transaction), and is **committed only if
`PRAGMA foreign_key_check` finds no violations**; otherwise it is rolled back and foreign keys are switched back on. Migration
009 uses this to rebuild two tables; tests prove a populated v6 database upgrades with data, links and triggers intact, and
that a broken rebuild rolls back completely (`tests/unit/test_migrations_upgrade.py`).

## Tables (47, including the FTS5 virtual table)
* **Core:** `agents`, `projects`, `tasks`, `task_dependencies`, `task_history`, `task_comments`, `task_deliverables`,
  `schema_migrations`.
* **Workforce:** `agent_lifecycle_events`, `agent_versions`, `agent_messages`, `executions`.
* **Workflows:** `workflow_definitions`, `workflow_runs`, `workflow_run_stages`, `workflow_events`, `scheduler_decisions`.
* **Governance:** `approvals`, `audit_log`, `operators`, `governance_unlock`.
* **Finance:** `budget_allocations`, `budget_category_limits`, `budget_entries`, `budget_reservations`,
  `budget_rejections`, `usage_records`.
* **Memory:** `memory_entries`, `memory_versions`, `memory_verification_events`, `memory_conflicts`, `memory_fts`
  (+ FTS5's internal `memory_fts_*` shadow tables).
* **Unity:** `unity_builds`, `unity_test_runs`, `unity_projects` (registry), `project_assets` (manifest), `unity_runs`.
* **Audit integrity (017):** `audit_chain_boundary` (permanent record of where the hash chain starts; earlier rows are preserved, unhashed and unverifiable), `audit_checkpoints` (append-only head records with an HMAC whose key lives in `data/audit_anchor.key`, outside the database), and a trigger that refuses any audit row without a chain hash.
* **Audit query indexes (016):** single-column indexes on `audit_log(actor|action|result|project_id)` (measured: queries sort by id, so these return rows in order without a temporary sort).
* **Director plans and stage outcomes (020):** `director_plans` (a plan is created as a draft; core fields immutable; status flow draft -> approved/rejected -> instantiated enforced by triggers; a decision records who and when and is final; an instantiated plan records its run), `workflow_stage_outcomes` (append-only; one outcome per stage instance), `workflow_run_stages.loop_no` (0 = original, n = n-th rework copy).
* **Provider activations (019):** `provider_activations` (append-only: only the call counter, which never decreases, and a one-time revocation can change). A row exists only after an owner consumed an approved external_api_activation and external_data_transfer approval for the project; it carries a call budget (1-1000) and an expiry (<= 24h).
* **Provider permissions (015):** `project_provider_permissions` (append-only history; an EXTERNAL provider needs an explicit per-project grant by a project admin, in addition to the owner-approved activation which still always refuses).
* **Money (014, 018):** since migration 018 every amount is an INTEGER number of minor units (`amount_minor`; `approvals.max_amount_minor`; `projects.approved_budget_minor`). `currency_exponents` fixes the decimals per currency (USD/EUR/GBP/CAD/AUD/CHF/SEK 2, JPY 0, KWD 3; update/delete refused; a test compares it with `core.money.EXPONENTS`). Insert guards on the four ledger tables and approvals refuse negative, fractional or > 10,000,000,000-minor-unit values. `money_migration_log` (permanent) holds, per converted column, row counts and totals before/after; its CHECK constraints abort the migration (rolling it back) if any row or total differs. Rejected attempts keep the attempted amount as text (`budget_rejections.attempted_amount`). Services convert major-unit input exactly with `Decimal` and refuse extra decimals instead of rounding. **Recovery:** a failed migration rolls back completely; restore the pre-upgrade backup (`data/backups`) if a database must return to schema 17. No payment processing exists.
* **Security operations (013):** `operator_sessions` (persisted session registry; append-only, revocation is final); `audit_log` gained `correlation_id`, `prev_hash`, `row_hash` (hash chain verified by `AuditManager.verify_chain`) and indexes on actor/action/result.
* **Access (012):** `project_members`, `project_member_events` (append-only); `projects.access_mode` ('open' legacy / 'members').
* **Production (011):** `project_milestones`, `deliverables`, `deliverable_versions`, `deliverable_reviews`, `quality_gates`,
  `release_plans`, `task_failures`, `checkpoints`. Projects gained genre, platform, engine, production_stage, execution_mode.

## Integrity enforced in the database (88 triggers)
Append-only: audit log, ledger, allocations, rejections, category limits, memory versions, verification events, agent
lifecycle/versions/messages, task comments, workflow definitions, scheduler decisions. Approvals: immutable request, final
decision, decider guard, no deletes. Tasks: protected `approval_category`, valid `gate_approval_id`, gated tasks cannot start
without an approval. Budget: `approved_budget` only via an allocation; actual rows need an approval and reference;
reservations immutable. Production (011): deliverable versions immutable, review history append-only,
approved deliverables cannot be replaced or un-approved, failure records and checkpoints append-only; finished Unity runs are immutable and undeletable; membership history
is append-only. Memory: verified and superseded content cannot be rewritten. These are defence in depth for the service
checks; anyone with file access can drop triggers (see `SECURITY.md`).

## Operations
Backup: `backup_database` (online SQLite backup API, verified, last 10 kept) via Settings or `... main backup`. Health:
integrity, foreign keys, schema current, FK consistency (`health_check.bat`). A new database is created and migrated by the first
start. No migration deletes user data; 009 copies rows into rebuilt tables inside the transaction.
