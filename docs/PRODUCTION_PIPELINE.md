# Production Pipeline (Phase 8)

Workflow `RPG_STUDIO_PIPELINE` v1.0.0 (`workflows/definitions/rpg_studio_pipeline.yaml`): **35 stages** in ten groups A-J, owned
by all 14 agents. It is configuration, not code, so studios can copy and edit it. Existing workflows (`RPG_GAME_PRODUCTION`,
`GAME_PRODUCTION`) are unchanged.

| Group | Stages (id) | Owners |
|---|---|---|
| A Research | market research, competitor/genre analysis, reference games + Steam requirements, audience | Research Analyst, Marketing |
| B Creative | game vision, core experience + pillars, visual identity | Creative Director, Art Director |
| C Game design | GDD, core loop + combat, progression/economy/inventory, systems (player, NPC, quests, save/load) | Game Designer |
| D Narrative | story + characters, world/factions/lore, quests + dialogue, consistency review | Narrative Designer, Worldbuilding Designer |
| E Technical | engine + code architecture, data models/performance/build targets, technical risks | Technical Director |
| F Planning | milestones + tasks, asset requirements, audio requirements, implementation plan, QA strategy | Studio Director, Asset Creator, Audio Designer, Unity Programmer, QA Engineer |
| G Production | programming, art/animation, audio, level design + content | Unity Programmer, Asset Creator, Audio Designer, Game Designer |
| H QA | functional + regression, performance + compatibility, build validation | QA Engineer |
| I Release prep | release checklist + compliance, store assets, pricing + localization | Release Manager, Marketing |
| J Publishing review | release-candidate review (gated), post-release plan | Release Manager |

## Configuration
Parameters (conditional stages via `run_if`, decided when the run is initialized): `has_narrative` (default true) removes the
four D stages; `has_audio` (default true) removes the audio planning and production stages. Dependencies are bridged around skipped
stages. Example: `plan_objective(project_id, "studio pipeline", "RPG_STUDIO_PIPELINE", {"has_narrative": False})`.
Stage **j_rc_review** carries an `external_publish` approval gate: it cannot start without a valid, human-approved,
single-use approval, and even then StudioOS publishes nothing.

## How a run proceeds
1. `director.plan_objective` -> structured, reviewable `ExecutionPlan` (layers, per-stage agents and readiness, approvals needed,
   blockers, rough hours, optional proposed cost, project context titles). Creates nothing.
2. `director.instantiate(plan, human, mode)` creates the workflow run and tasks; `prepare_approval_requests` files **pending** requests.
3. `scheduler.run` (human) or `scheduler.autonomous_tick` (bounded_local only) executes eligible tasks one at a time through the
   agent runtime and a provider; output goes to REVIEW.
4. A human reviews; agents attach deliverables (`production/deliverables.py`); quality gates and release readiness measure the result.

## Limits
Planning is keyword/rule based; it does not understand free-form objectives or estimate real effort (4 placeholder hours/stage,
labelled as such). With the deterministic provider, stage output is canned and meant for exercising the machinery, not for real
design work. No real AI provider is connected.
