# User Guide

## First run: create operators, then sign in
1. `scripts\setup.bat`, then in a terminal (with `set PYTHONPATH=src`):
   `.venv\Scripts\python.exe -m studioos.studio.main operator-add YourName` - the **first** operator is the `owner`.
   Passphrases need 12+ characters; names cannot contain words like agent, system, bot, claude, assistant, admin.
2. Add colleagues (needs an owner sign-in): `operator-add "Alice Approver" --role approver` (roles: owner, approver,
   operator, viewer - see the table in `docs/SECURITY.md`). `operators` lists them.
3. `scripts\run_dashboard.bat`, then sign in from the sidebar. Until you sign in the dashboard shows **nothing** except the sign-in
   form (on every URL); a `viewer` can see what their projects contain but change nothing. You see only projects you are a member of. The name you type anywhere else carries no authority.

## Pages (fourteen, in this order; details in `docs/DASHBOARD.md`)
- **Studio Overview** - studio name, active projects, project health with reasons, task totals, pending approvals, budget
  utilization (n/a until a budget is approved), recent decisions and audit events, production warnings.
- **Projects** - create (members-only, you become the owner), edit, milestones, team, **members and roles** (owner, admin, operator,
  reviewer, viewer), execution mode (owner for supervised/bounded_local). Members-only projects are invisible to non-members;
  older projects are 'open' until a project owner or the studio owner switches them.
- **AI Workforce** - the 14 role definitions with state, current task, last execution, history, provider status; activate,
  deactivate, pause, resume. A registered agent is a definition, not a running AI, and never holds approval/purchase/publish authority.
- **Task Management** - list and board, filters, create (acceptance criteria required), assign, transition, dependencies,
  blockers, approval state. **Owners** can change a task's approval requirement.
- **Workflow Management** - templates (incl. the 35-stage `RPG_STUDIO_PIPELINE`), runs, stage dependencies, recovery state.
- **Governance Overview** - read-only: pending approvals, approval history, policy decisions, budget usage and reservations, limited to the
  projects you may view. Decide approvals on *Governance and Approvals*.
- **Security and Access** - project access overview (mode, members, roles, your role, warnings for legacy open projects) and membership
  history; studio owners also see security events, denials, failed sign-ins and the audit-chain status, and administer operators (inspect
  permissions, change role, disable / re-enable, end sessions, create) - every destructive action needs a confirmation box and the backend
  enforces the permission.
- **System Health** - health checks, schema and migrations, agent / workflow / execution health, Unity configuration (Unity validated with a
  real installation: **no**), backup status and integrity, audit chain. Readable by any signed-in operator.
- **Scheduler and Studio Director** - plan preview (rule-based, creates nothing), create a workflow from a plan, run controls, scheduler
  preview (eligible/blocked with reasons), run ONE task, execution history, assignments, failed tasks (inspect, retry/resume, cancel),
  partial work and checkpoints.
- **Governance and Approvals** - pending queue and history with risk and evidence; approve/reject/**revoke** (verified human).
- **Budget and Finance** - approved, allocated, planned (proposed), committed (reserved), actual, remaining; ledger, rejections.
- **Studio Memory** - full-text search, verification status and history, provenance, versions, conflicts (resolve/dismiss), supersede;
  only a verified human with the right permission verifies or resolves.
- **Production and Unity** - register/inspect a Unity project, assets, builds and tests, deliverables and their review, quality
  gates, release plans (nothing is ever published).
- **Reports and Settings** - progress, agent execution, QA, budget and release-readiness reports, provider status, health,
  configuration, backup, log level, demo data.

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

## Features that are partly Python-API only
Agent runtime and messaging, the scheduler, the rule-based Studio Director, task comments/deliverables/archive, budget
reservations and category limits, memory supersede/conflict handling and full-text retrieval are available through the
services in `studio/orchestrator.py` (examples in `docs/NEXT_SESSION_HANDOVER.md`). Every governed action still needs a verified
human principal. The Director plans from keywords and cannot approve or execute anything; the scheduler runs one eligible task at
a time, never bypasses an approval gate, and sends output to review. No real AI provider is connected.
Large spend or budget-change approvals (above `STUDIOOS_SPEND_OWNER_THRESHOLD`, default 1000) need an **owner** to decide.
Memory entries now carry a verification status (unverified, agent_generated, human_reviewed, human_verified, superseded).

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


## Newer controls (final campaign)
Every control below only collects input: the backend authorizes each action, and a refusal is shown as an error, never a crash.
* **Scheduler and Studio Director -> Stored plans:** write a structured objective (title, description, criteria, constraints, priority,
  workflow), choose the planner (`rule_based`, or `ai_assisted` through a LOCAL model only) and store it as a **draft**. A person with
  approval rights approves or rejects it; an operator then creates the run. *Analyse* lists ready tasks that could run side by side
  (nothing is started). **Scheduler** tab: *Run the next eligible task*, and *Bounded local autonomy* (only when an owner set the project
  to `bounded_local`; one step per click, no background loop).
* **Workflow Management:** *Stage outcomes and checkpoints* - record the outcome of a completed stage (continue / skip later stages /
  bounded rework) with a note; checkpoints record where a run stood. *Workflow definitions* shows versions and hashes; owners can persist
  the current definitions.
* **Budget and Finance:** category limits, reservations (needs an approved scoped approval and a unique reference) and release. Amounts are
  typed as text and must fit the currency (USD 2 decimals, JPY 0, KWD 3).
* **AI Workforce -> Messages:** read-only agent messages, limited to projects you can view (people do not send agent messages).
* **Reports and Settings:** *AI provider setup* (keys are never typed here), *Encrypted backups* (create, verify, restore to a NEW file,
  remove old ones - owner), log level, demo data.
Role behaviour is tested for the studio owner/admin, a project-owner operator, a reviewer (approver), a viewer and a signed-out visitor
on every page (`tests/integration/test_dashboard_wp10.py`).

## Reviewing deliverables
A deliverable is approved by a human other than the one who wrote or submitted it, as long as another eligible reviewer exists in the
project (a studio with a single reviewer may approve its own work; that is recorded as self-reviewed). Approved content is frozen.

## Deleting projects, tasks and resetting the workspace
Projects page: **Delete project...** (type the exact name). Task Management: **Delete task...**. Production > Release: **Delete release plan...**
for a draft or rejected plan. Reports and Settings > System: **Reset workspace...** (studio owner only). Every dialog first shows what will be
removed and what must stay (append-only history is hidden, never erased), and offers **Archive** where it is the better choice. Nothing runs
until you confirm. Details and the per-module decisions are in `docs/DELETION.md`.
