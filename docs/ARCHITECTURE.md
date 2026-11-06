# Architecture

Modular monolith. One SQLite database, one process, composition root = `StudioOrchestrator`.

```
Dashboard (Streamlit, sign-in)  /  CLI (studio/main.py, operator auth)
                    |
            StudioOrchestrator ──── EventManager (in-process pub/sub)
                    |
   IdentityService (operators, signed Principals)   FileAccessPolicy (path allowlists)
                    |
 ┌──────────┬───────┴───────┬───────────────┬──────────────┬──────────────┬──────────────────────┐
 agents     tasks           workflows       governance     memory         integrations
 registry   task_manager    registry        approvals      memory_manager unity (read-only + records)
 base_agent dependency_mgr  engine          budget (ledger)               git (read-only allowlist, redacted)
 execution  validator       (run lifecycle) audit, policy                 steam (checklist only)
 adapter
                    |                                providers: deterministic (thread | process-isolated)
        core: config · database(transaction, backup) · migrations · models      | claude_assisted | external_api(disabled)
              identity · fs_policy · permissions · exceptions · logging · health
                    |
        SQLite (database/migrations/001..006, triggers enforce key invariants)
```

## Trust boundary (Phase 1.1)
* A governed operation takes a **`Principal`**, issued by `IdentityService` (humans: after passphrase authentication;
  agents/system: by trusted infrastructure) and HMAC-signed. Services call `identity.require_human(principal, permission)`.
  Plain-string actors remain only as **unverified audit labels** for non-governed edits.
* Authority is looked up from the operator's **current role in the database** at call time (see the role table in
  `SECURITY.md`), not from anything the caller supplies.
* Defence in depth: database triggers independently enforce the approval-gate, approval-decider, budget-allocation and
  append-only (audit, ledger, memory-history) rules, so a coding mistake in another path cannot silently bypass them.
* Limits (see `SECURITY.md` section 7): the boundary protects against caller-supplied identities, not against
  malicious code inside the same process or direct file access to SQLite.

## Database (22 tables)
Core: `agents` · `projects` · `tasks` · `task_dependencies` · `task_history` · `audit_log` (append-only, with
`actor_verified`) · `schema_migrations`.
Governance: `approvals` (scoped, revocable) · `budget_entries` (append-only ledger) · `budget_allocations` (append-only)
· `budget_rejections` (append-only) · `usage_records` (non-financial) · `governance_unlock` (marker for the one
sanctioned approval-requirement change).
Identity: `operators`.
Workflow/execution: `workflow_runs` · `workflow_run_stages` · `workflow_events` · `executions`.
Memory: `memory_entries` · `memory_versions` (append-only).
Unity: `unity_builds` · `unity_test_runs`.
Foreign keys on, WAL for file DBs, UTC ISO timestamps, `uid` unique ids, `PRAGMA user_version` = schema version.
Writes use `transaction()` (BEGIN IMMEDIATE, nested SAVEPOINTs, per-connection lock).

## Task state machine
`draft → pending → ready → assigned → in_progress → review → completed`, plus `blocked`, `revision_required`,
`failed` (→ `pending` = retry), `cancelled`. Starting work needs completed dependencies, an active assignee and, if gated,
a valid approval. Review → completed/revision requires a verified human with `review_tasks`.

## Workflow runs
`RPG_GAME_PRODUCTION` (13 stages) generates tasks + dependencies. Modes: `planning_only` (stages cannot start) and
`manual_execution` (set deliberately, audited). Retry limits, recovery, pause/resume/cancel, event history.

## Execution honesty model
Separate facts per task: agent registered · task scheduled · task executed · AI execution completed (attested by a
verified human) · result verified (verified human). Providers: deterministic (registered handlers; thread, or
process-isolated for enforceable timeouts), claude_assisted (prepares a brief; a human runs Claude Code and attests),
external_api (always disabled).

## Deviations from the requested structure (and why)
| Requested | Actual | Reason |
|---|---|---|
| top-level `core/ studio/ ...` packages | `src/studioos/...` | src layout avoids name clashes with data dirs (`agents/`, `memory/`, `projects/`) |
| `agents/definitions/` | `agents/<id>/profile.yaml` + `instructions.md` | one folder per role keeps the long instruction text beside its definition |
| `dashboard/pages/` | `dashboard/views/` with `st.navigation` | **Streamlit's legacy `pages/` auto-discovery crashes the app after any widget interaction** (found in Phase 1.1); a differently named package avoids it |
| `core/` file list | added `identity.py`, `fs_policy.py`, `health.py`; backup in `database.py` | identity/path policy and health belong with core infra |
| `workflows/definitions/` | `src/studioos/workflows/definitions/*.yaml` | shipped with code |
| separate `integrations` modules | `unity/project.py`, `unity/records.py`, `git/`, `steam/` | read-only inspection vs DB records |
