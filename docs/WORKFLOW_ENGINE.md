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
evaluated once, at initialization. *Runtime branching is done through recorded outcomes (below).*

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


## Outcome-based branching (WP9, schema 20)
A stage definition may declare `outcomes: {name: {action, target|targets, max_loops}}` (GAME_PRODUCTION v1.1.0 declares `passed` and
`needs_rework` on `quality_assurance`). After a stage instance is **completed**, a verified HUMAN with review rights records one outcome
(`WorkflowEngine.record_outcome`, project action `workflow.outcome`; agents, system principals, viewers and non-members are refused).
Recording is permanent (one outcome per stage instance, append-only table) and audited, and the run must be `running`.
* `continue` - nothing changes.
* `skip` - the listed later stages and everything that depends on them are cancelled if none has started (otherwise the outcome is
  refused and nothing changes). A cancelled stage no longer blocks run completion.
* `rework` - creates new pending tasks (`<stage>#<n>`, same agent, criteria, deliverables and gates, title `Rework n: ...`) for the path
  from the rework target to this stage, wires them like the originals, and makes the later stages wait for the re-check. Bounded by
  `max_loops` (default 2); the next attempt is refused and needs a human decision. Refused if a later stage has already started.
Outcome branching needs the definition version the run was created from. Nothing is executed by branching: it only creates or cancels tasks.
`checkpoint(run_id, actor, label)` (and an automatic one after every outcome) records a snapshot of stage statuses as an event.

## Studio Director plans (WP9)
`StructuredObjective` (title, description, success criteria, constraints, priority, workflow, parameters, deadline) is validated and bounded.
`propose_plan` stores a **draft** plan with one of two planners; either way **a human with approve_requests must approve it and a human
with operate must instantiate it** (`decide_plan`, `instantiate_plan`; actions `director.plan|decide_plan|instantiate`, default deny,
agents never). Approval is final; an approved plan is re-checked against the current workflow version and current blockers when
instantiated, and can be instantiated once.
* `rule_based` - the keyword rules (unchanged).
* `ai_assisted` - asks a **local, non-external** provider to choose among the registered workflows. The answer is a *proposal*: it must
  be JSON with only `workflow_id` (a registered one), `parameters` (that workflow's own parameter names, short scalars) and a short
  rationale; anything else is refused and nothing is stored. It never creates tasks, stages or approvals. External providers (Anthropic,
  OpenAI) are refused because they are gated per task and planning has no task. **Tested only with scripted providers; the quality of a
  real local model's choices has not been evaluated.**
`parallel_batch(project, principal, max_batch)` lists ready tasks that could run side by side (distinct agents, no shared deliverable,
gates satisfied). It is analysis only: the scheduler stays sequential and bounded and nothing is started.
Not implemented: effort estimates beyond the placeholder 4 h/stage, automatic agent re-selection when an agent is unavailable (the plan
reports it as a blocker), true concurrent execution.
