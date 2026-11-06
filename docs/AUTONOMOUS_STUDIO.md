# Autonomous Studio (Phase 8)

"Autonomous" here means *bounded, local, gated and audited*. There is **no unrestricted mode**, and nothing external (publishing,
spending, communication, uploads) can be performed by StudioOS at all.

## Execution modes (per project, `projects.execution_mode`)
| Mode | Allowed | Who can set it |
|---|---|---|
| `planning_only` | analyse, plan, draft, estimate. Scheduler and Unity execution are refused. | operator or above |
| `supervised` (default; matches Phase 1-5 behaviour) | a verified human triggers each run (`scheduler.run`, Unity runner) under every gate | owner (`change_governance`) |
| `bounded_local` | additionally, `scheduler.autonomous_tick`: ONE eligible task per tick, local providers only (`deterministic`, `claude_assisted`), only for that project; output still goes to human review | owner |

Every mode keeps: approval gates re-checked at the execution boundary, budget/policy checks, output validation, audit, retry
limits. Mode changes are audited (`project.execution_mode_changed`). Agents can change nothing about modes.

## Studio Director (rule-based, not an AI)
Receive objective -> retrieve context (**only this project's** human-reviewed/verified memory) -> choose workflow by keyword rules ->
structured plan -> tasks with agents, dependencies, rough hours and optional cost proposal -> required approvals -> workflow
run -> `monitor`/`studio_report` (blockers, escalations, unaccepted deliverables, stalled tasks, gates, releases, failures).
`collaboration_map(plan)` shows who hands which deliverable to whom. The Director cannot approve, execute, change lifecycle or write
studio memory; its approval requests are filed as a system principal and wait for a human.

## Multi-agent collaboration
Hand-offs are *task dependencies* plus *deliverables*, never free-form instructions: an agent receives a task whose acceptance
criteria come from the workflow definition. Agent messages (Phase 2) are append-only data and never change state. Deliverables are
validated (type, size, project, task belongs to the same project) and reviewed by humans.

## Failure recovery (`production/recovery.py`)
* Classification: `transient` (timeouts, locks, OS errors), `permanent` (validation, disabled/unconfigured provider), `policy`
  (governance refused), `unknown`.
* Retry: human only, FAILED -> PENDING, max 3 per task, never for `policy`/`permanent` failures, and a **non-idempotent** failure
  needs `confirm_not_executed=True` (the human states the action did not take effect). Refusals are audited.
* Stalled detection (in progress with no change and no open execution), append-only failure records and checkpoints, cancellation
  with a reason, failure report, plus Phase 2-3 restart recovery (`recover_after_restart`).
* Scheduler failures are recorded automatically; a failed *execution* leaves the task in progress and is reported, it does not
  auto-retry.

## Not implemented / honest limits
Concurrency is sequential. No scheduler daemon: `autonomous_tick` must be called (by a person's script or a task scheduler); there
is no background loop. No real AI provider, so "autonomy" currently drives the deterministic/human-attested providers only.
Checkpoints are records for humans/tools; no automatic resume-from-checkpoint of partial work exists.
