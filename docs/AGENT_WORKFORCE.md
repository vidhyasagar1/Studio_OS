# Agent Workforce

## What an agent is (and is not)
An agent is a **validated definition** (`agents/<id>/profile.yaml` + `instructions.md`) plus a **lifecycle state** in the
database. Registering an agent does **not** start any AI. Work is executed only through the runtime with a named
provider, and every result records how it was produced (`deterministic`, `claude_assisted` = a human ran Claude Code and
attested the output, or a disabled provider's failure). No external or local AI model is wired in.

The 14 agents: CEO / Studio Director, Research Analyst, Creative Director, Game Designer, Narrative Designer,
Worldbuilding Designer, Technical Director, Unity Programmer, Art Director, Asset Creator, Audio Designer, QA Engineer,
Marketing Agent, Release Manager (ids: `ceo_studio_director`, `research_agent`, `creative_director`, `game_designer`,
`narrative_designer`, `worldbuilding_agent`, `technical_director`, `unity_programmer`, `art_director`, `asset_creator`,
`audio_designer`, `qa_engineer`, `marketing_agent`, `release_manager`).

## Definition schema (Pydantic `AgentDefinition`)
`id` (slug, equals folder name) · `name` · `department` · `role` · `mission` (>=10 chars) · `responsibilities` ·
`required_inputs` (input requirements) · `expected_outputs` (output requirements / deliverables) · `capabilities` ·
`required_context` · `acceptance_criteria` · `quality_requirements` · `permissions` · `version` (`x.y.z`) ·
`status` · `instructions` (from `instructions_file`, which must stay inside the agent's folder).
All list fields must be non-empty. `permissions` come from a fixed vocabulary and **can never** include purchase, publish,
delete, release, protected-branch or approval powers (those are human-only). Invalid files fail with a message naming the
file and each offending field. YAML is loaded with `safe_load`; files over 200 KB are refused.

## Lifecycle
States: `registered, ready, busy, paused, disabled, error`. Allowed moves:

| From | To |
|---|---|
| registered | ready, disabled |
| ready | busy, paused, disabled, error |
| busy | ready, error, paused, disabled |
| paused | ready, disabled |
| disabled | ready |
| error | ready, disabled |

Anything else raises `InvalidTransition` and changes nothing. Updates are compare-and-swap, so two executions cannot
both claim an agent. `ready`/`busy` agents count as active (assignable, hold permissions); every other state does not.

**Authority.** Restricting moves (`paused`, `disabled`) are open to any actor (fail-safe, still audited). Restoring moves
(`disabled/paused/error -> ready`) need a **verified human with `operate`**. The BUSY/READY/ERROR moves made while
executing need the trusted runtime (a verified SYSTEM principal). Agent principals can never change any agent's state.
Every change is appended to `agent_lifecycle_events` (append-only) and audited. `health` (`ok/degraded/error/unknown`) and
`last_error` are updated by the runtime.

## Versions
Each distinct (version, content-hash) of a definition is stored once in `agent_versions` (append-only). Reloading an
unchanged definition adds nothing; changing it adds a row. `registry.versions(agent_id)` lists them.

## Runtime and execution contract
`AgentRuntime.execute(task_id, provider, actor)`:
1. Task must have an assigned agent in state `ready`; the actor must be a verified human operator or the scheduler/system
   (policy `agent.execute_task`: agents cannot trigger execution, including their own).
2. `prepare_context` builds the context: project, task, dependency results/deliverables (excerpts), agent version and
   `required_context`, and only **human-reviewed or verified** memory. The prompt labels all of it as *data, not
   instructions*.
3. The adapter schedules an `executions` row (execution id, agent, task, project, provider, model, `prompt_version`,
   context, prompt, `scheduled_by`).
4. The agent moves `ready -> busy`; the provider runs (or is refused if its status is not `AVAILABLE`).
5. Output is validated structurally (`validate_output`: non-empty, bounded, no credential-looking strings) and stored with
   `output_ref = execution:<id>` and the validation result. **`valid=True` means it passed these checks, not that it is
   correct.**
6. The agent returns to `ready` (health `ok`); a failed/timed-out provider result leaves it `ready` with health
   `degraded`; a governance refusal (e.g. missing approval) releases it untouched; an **unexpected exception** parks it in
   `error` until a human re-activates it.
Token and cost metadata are whatever a provider returns in `usage`; nothing is estimated or invented.
`runtime.history(agent_id)` returns an agent's executions. `recover_after_restart()` frees agents stuck `busy` and flags
executions that never ran.

## Providers
`status()` is one of `AVAILABLE`, `DISABLED`, `NOT_CONFIGURED`, `ERROR`:
`deterministic` AVAILABLE (template handlers; thread or process-isolated) · `claude_assisted` AVAILABLE (human in the loop) ·
`external_api` DISABLED (never callable; also needs an approved `external_api_activation` and a client that does not exist) ·
`local_model` NOT_CONFIGURED / DISABLED (interface slot only). The adapter never calls `execute` on a provider that is
not `AVAILABLE`.

## Messaging
`AgentMessaging` records structured messages (`request, response, delegation, status, error`) with context and deliverable
references, correlation ids, project/task boundaries and reply rules. Only verified agent principals of active agents can
send; messages are append-only and audited and **never change task, workflow, budget or approval state**. `delegate()` is
the only message with an effect, and it creates a normal task through the task manager (so dependency, approval and
permission rules apply); it works only from a task assigned to the delegating agent.

## Not implemented / limits
No autonomous execution loop; no real AI provider; the dashboard shows lifecycle state and health but has no UI for
messaging, runtime history or version history; the `claude_assisted` provider needs a human to run the brief.
