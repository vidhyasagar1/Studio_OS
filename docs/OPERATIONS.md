# Operations

## Start StudioOS (Windows 11)
```bat
scripts\setup.bat
set PYTHONPATH=src
.venv\Scripts\python.exe -m studioos.studio.main operator-add YourName      :: first operator = owner; hidden passphrase prompt
scripts\health_check.bat                                                   :: expect schema 12, 14 agent definitions, exit 0
scripts\run_dashboard.bat                                                  :: http://localhost:8501, sign in from the sidebar
scripts\run_tests.bat                                                      :: ~4 minutes
```
Use `;` between `PYTHONPATH` entries on Windows. Your dev database `data\studioos.db` is git-ignored and migrates to schema 12 on
first start (take a backup first: Settings -> "Create database backup", or `... studioos.studio.main backup`).

## Configuration (`.env`, every variable is listed in `.env.example`)
New for Phases 6-8: `STUDIOOS_STUDIO_NAME`, `STUDIOOS_UNITY_EXECUTION_ENABLED` (default false), `STUDIOOS_UNITY_EDITOR_PATH`,
`STUDIOOS_UNITY_RUN_TIMEOUT`. Put your Unity projects under a folder listed in `STUDIOOS_UNITY_ROOTS` (default `.\unity`).

## Day-to-day tasks
| Task | How |
|---|---|
| Create a project | Projects page -> Create project (genre, description), then edit profile/milestones |
| Register a Unity project | Production and Unity -> Unity project -> absolute path inside an approved root -> Register -> Inspect |
| Run a workflow | Python: `plan = o.director.plan_objective(pid, "studio pipeline", "RPG_STUDIO_PIPELINE")`; `o.director.instantiate(plan, me, "manual_execution")`; then `o.scheduler.run(pid, me, limit=1)`. Or Workflow Management for run controls |
| Review an agent deliverable | Production and Unity -> Deliverables -> open -> Approve / Request revision / Reject (needs `review_tasks`) |
| Inspect QA results | Production and Unity -> Builds and tests; Quality gates; Reports and Settings -> QA |
| Prepare a release | Production and Unity -> Release: plan, checklist, attach verified build, candidate, request approval, decide it in Governance and Approvals, then "Record approval as cleared" |
| Allow Unity builds | set `STUDIOOS_UNITY_EDITOR_PATH` to your `Unity.exe`, `STUDIOOS_UNITY_EXECUTION_ENABLED=true`, restart; project must be `valid` and not `planning_only` |
| Change execution mode | Projects -> Execution mode (owner for supervised/bounded_local) |
| Recover failures | `o.recovery.failure_report(pid)`, `retry_task(task_id, me)` (max 3), `cancel_task` |

The new services (scheduler, director, recovery, release readiness...) are partly Python-API only; examples are in
`NEXT_SESSION_HANDOVER.md`.

## Health and logs
`scripts\health_check.bat` (db integrity, FK, schema, agent definitions, allowed folders, external API disabled). Logs in `logs\`
(structured, secrets redacted). Unity run output is under the evidence root (`data\evidence\unity_runs\<project>\<run>\`).

## Backups and restore
`backup` (needs an operator sign-in) creates an encrypted, verified backup plus manifest in `data\backups`; `backup-list`,
`backup-verify <id>`, `restore <id> --yes [--replace-live]` and `backup-prune --keep N` complete the set. Restoring writes a new
validated file by default; `--replace-live` backs up the current database first and swaps atomically (stop every StudioOS process
first). Read `BACKUP_RESTORE.md`, especially its limits: backups are bound to the Windows user profile.

## Feature status
| Feature | State |
|---|---|
| Dashboard 10 pages, services, audit | operational |
| Unity registry, inspection, assets, C# inventory | operational (tested on synthetic projects) |
| Unity build/test execution | implemented, **disabled by default**, needs external configuration; validated with a real Unity 2022.3.28f1 on a minimal probe project only (see `UNITY_INTEGRATION.md`) |
| Deliverables, gates, release preparation, recovery | operational |
| Studio Director | operational but rule-based; planning only |
| Bounded local autonomy | implemented; deterministic/human-attested providers only; manual `autonomous_tick` (no daemon) |
| Real AI providers (Anthropic, OpenAI, local model) | clients implemented and mock-tested; disabled / not configured by default; never live-tested here |
| Publishing, Steam, spending, external communication | disabled by design |

## Human approval is still required for
Approvals/rejections, release clearance, budget approval and revisions, expenditure, execution-mode widening (owner), asset and
deliverable review, QA/compliance sign-off, gate changes to governance, and anything external. Direct `git push` cannot be stopped
by the app: enable GitHub branch protection on `main`.

## Project access (members-only projects)
* New projects made on the Projects page are members-only; you become the owner. Manage members under *Access control* (add, change role,
  remove, switch open/members). Roles: owner, admin, operator, reviewer, viewer (see `GOVERNANCE.md`). Pre-existing projects are `open`
  until you switch them (the page warns). If nobody can see a project, the studio owner can still administer its membership.

## Recovery
Scheduler and Studio Director page -> Failures and recovery: inspect a failed task (failures, executions, retries left, advice), retry or
resume (a non-idempotent action needs the "I verified it did NOT take effect" box), cancel with a reason, review partial work and
validate checkpoints. Nothing is repeated automatically and there is **no background scheduler**: `autonomous_tick` must be called
explicitly and only works in `bounded_local` projects.

## Real-browser tests (opt-in)
`set STUDIOOS_BROWSER_TESTS=1` then `.venv\Scripts\python.exe -m pytest tests/browser -q` (needs Chrome or Edge; about 90 seconds).
Skipped otherwise.

## External AI provider readiness
Settings -> "AI provider setup" (or `o.provider_activation.readiness("anthropic", project_id)`) shows the checklist; `request_activation` files two
critical approvals; an owner's `activate` consumes both and opens a bounded activation (call limit, <= 24h). Keys come only from your own
`.env`; no Claude Code credential is ever read. Usage is recorded as non-money usage rows. Full guide: `AI_PROVIDER_SETUP.md`.
