# User Guide

## First run: create operators, then sign in
1. `scripts\setup.bat`, then in a terminal (with `set PYTHONPATH=src`):
   `.venv\Scripts\python.exe -m studioos.studio.main operator-add YourName` - the **first** operator is the `owner`.
   Passphrases need 12+ characters; names cannot contain words like agent, system, bot, claude, assistant, admin.
2. Add colleagues (needs an owner sign-in): `operator-add "Alice Approver" --role approver` (roles: owner, approver,
   operator, viewer - see the table in `docs/SECURITY.md`). `operators` lists them.
3. `scripts\run_dashboard.bat`, then sign in from the sidebar. Without signing in the dashboard is **read-only**; a
   `viewer` is read-only too. The name you type anywhere else carries no authority.

## Pages
- **Studio Overview** - real counts, tasks by status, execution lifecycle, next actions, recent activity.
- **Agent Workforce** - the 14 role definitions (mission, permissions, instructions); activate/deactivate.
  A registered agent is a definition, not a running AI, and can never hold approval/purchase/publish authority.
- **Projects** - create/archive projects, workflow progress, read-only Unity folder validation (folder must be inside
  the configured Unity roots), build records.
- **Task Management** - filter/search, create (acceptance criteria required before submission), assign, transition,
  dependencies, history, execution flow (schedule -> run -> attest -> verify). **Owners** can change a task's approval
  requirement (audited, only before work starts).
- **Workflow Management** - initialize `RPG_GAME_PRODUCTION` (planning-only by default), start/pause/resume/cancel,
  begin stages (enter an approval id for gated stages), retry/recover failed stages, execution history.
- **Approval Center** - pending queue; approve/reject/**revoke** (needs `approve_requests`); request approvals. Spend
  approvals name a project, a maximum amount and a currency.
- **Budget Management** - approved budget (needs `approve_budget`), planned spend, **actual expenditure** (see below),
  ledger, allocation history, rejected attempts, non-financial usage records.
- **Studio Memory** - studio/project/agent notes, versions, provenance, conflicts. Trust comes from who wrote it: agent
  text is `ai_unverified` until an authorized human verifies it.
- **Quality Reports** - completion evidence, unverified work, ingested Unity test results (file must be in the allowed
  evidence/Unity folders); save reports as Markdown.
- **Settings** - non-secret config, health checks, providers, backup, log level, demo data.

## Typical flow (Claude Code as the executor)
1. Create a project; Workflow page -> initialize `RPG_GAME_PRODUCTION`; start it.
2. Switch the run to `manual_execution` only when you intend to start work.
3. Task page -> schedule a `claude_assisted` execution -> copy the brief into interactive Claude Code -> paste the output
   back and **attest** it -> **verify** it -> review the task (needs a human with `review_tasks`).
4. Gated work: request an approval, have an approver approve it, enter its id when starting the task/stage. Revoking it
   later stops further execution.
5. Check Quality Reports for completed-but-unverified work.

## Recording spend (there is no override)
1. An approver sets the project's approved budget (currency is fixed once records exist).
2. Someone requests a **purchase** or **paid subscription** approval naming the project, maximum amount and currency; an
   approver approves it.
3. An authorized human (`record_expenditure`) records the expenditure: amount, currency, category, **reference**
   (invoice/receipt id), approval id. Overspend, duplicates, wrong project/currency/amount, revoked or reused approvals are
   rejected, and the rejection is recorded. Time/quota tracking belongs in *usage records*, not the ledger.

## Allowed folders
Unity validation, XML ingestion, Markdown import and build evidence only accept absolute paths inside the folders in
`STUDIOOS_UNITY_ROOTS`, `STUDIOOS_IMPORT_ROOTS`, `STUDIOOS_EVIDENCE_ROOTS` (see `.env.example`). To use your Unity project,
set `STUDIOOS_UNITY_PROJECT_PATH`. `health_check` warns if a root is far too broad.

## Demo data
Settings -> "Load demo data" creates `[DEMO] Sample RPG ...` (planning-only). It is labelled wherever it appears.

## CLI
`set PYTHONPATH=src` then `.venv\Scripts\python.exe -m studioos.studio.main <init|health|backup|status|agents|workflows|report|operators|operator-add|seed-demo|unity-check>`.
Commands that change governed state ask for the operator name and a hidden passphrase prompt.

## Backups / data
`data\studioos.db` (+ `-wal`), backups in `data\backups` (Settings or `backup`). Both gitignored and **unencrypted**.

## Troubleshooting
- "a name string is not proof of identity": sign in; typed names have no authority.
- "operator is temporarily locked": 5 wrong passphrases lock an operator for 15 minutes.
- "session expired / signed out / role changed": sign in again.
- "path is outside the allowed folders": use a folder under one of the configured roots.
- Approval refused: must be pending, unexpired, unused, unrevoked, the right category (and project/amount/currency).
