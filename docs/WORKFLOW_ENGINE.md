# Workflow Engine, Scheduler and Studio Director

## Definitions
YAML in `src/studioos/workflows/definitions/`, validated by Pydantic (unique stage ids, known dependencies, no cycles,
acceptance criteria on every stage, known agents). Fields: `id`, `name`, `version`, `description`, `max_retries`, `stages[]`
(`id, name, agent, description, deliverables, acceptance_criteria, depends_on, priority, max_retries, approval_category,
run_if`).

Built-in workflows:
* **`GAME_PRODUCTION`** (13 stages): research_market -> creative_direction -> game_concept -> game_design -> {narrative_design,
  worldbuilding, technical_design} -> production_planning -> asset_production (conditional) -> implementation ->
  quality_assurance -> release_preparation -> publishing_review (**gated: external_publish**; StudioOS never publishes).
* **`RPG_GAME_PRODUCTION`** (13 planning stages): research, concept, direction, design, narrative, worldbuilding,
  technical, Unity, art, audio, QA, marketing and release *planning*.

## Versions
`register_definitions()` stores each definition as an immutable (workflow, version, content-hash) row in
`workflow_definitions` (idempotent; a changed definition adds a row). A run records the version it was created from.

## Runs (instances) and stages
`initialize(workflow, project, actor, mode, parameters)` generates one task per stage (assigned to the stage's agent, with
dependencies, criteria, deliverables and approval gate), submits them, and records the run, its stage mapping and a
`initialized` event. The project must be `active`. Statuses: `initialized, running, paused, completed, failed, cancelled`.
Modes: `planning_only` (stages cannot be started; the default) and `manual_execution` (set deliberately, audited).

**Conditional stages.** A stage with `run_if: {param, equals | in, default}` is included only if the run's `parameters`
satisfy it. Skipped stages create no task and their dependents are re-linked to the skipped stage's prerequisites. This is
evaluated once, at initialization. *Outcome-based branching at runtime is not implemented.*

**Failure handling.** A failed stage can be retried up to its limit (`retry_stage`); `recover` retries every failed stage
with retries left and reports the exhausted ones; the run becomes `failed` when a stage exhausts its retries. Pause, resume
and cancel are supported (cancel cancels all unfinished tasks). Task events keep the run status in sync.

**Restart recovery.** Everything is persisted. `recover_after_restart()` re-synchronises running/paused runs and reports
in-progress tasks that need a human; it never re-executes anything. `StudioOrchestrator.from_settings` calls it (together
with the agent runtime's recovery) at start-up; it is idempotent.

## Scheduler (`studio/scheduler.py`)
Deterministic and **sequential**: no threads, timers or background loops; at most 5 tasks per call.
* `plan(project_id)` evaluates every candidate task of **one** project and records each decision (and reason) in
  `scheduler_decisions` (append-only).
* A task is eligible only if: status is `assigned/revision_required/in_progress`; no execution is pending and it has not
  already executed (a human revision request re-opens it); dependencies are complete; any workflow run is `running` in
  `manual_execution`; its project is active; its agent is `ready`; and, if gated, a valid approved approval **requested for
  that task** exists (consumed when the task starts).
* `run(project_id, principal, provider, limit)` needs a verified human operator or a system principal (never an agent),
  starts each eligible task, executes it through the agent runtime and, when the output passes validation, moves the task to
  `review`. That means only "output exists, a human must review it". If an execution crashes after being scheduled it blocks
  that task until a verified human closes it with `ExecutionAdapter.abandon(execution_id, principal, reason)`.

## Studio Director (`studio/director.py`)
A **rule-based** planner (no AI model; documented keyword rules). `recommend_workflow`, `plan_objective` (structured
`ExecutionPlan`: tasks, effective dependencies, dependency layers, blockers such as unavailable agents, approvals required,
recommendations such as "no approved budget"), `instantiate` (needs a verified human), `prepare_approval_requests` (files
**pending** approvals for gated stages; deduplicated; cannot decide them) and `monitor` (progress, blockers, escalations
that need a human, overdue work). It never executes work, approves anything or bypasses governance.

## Not implemented
Runtime outcome-based transitions, bounded concurrency (everything is sequential by design), automatic completion of
tasks, and a dashboard for the scheduler/director.
