# Next session handover (updated after every work package)

Branch `develop`, remote `origin` (https://github.com/vidhyasagar1/Studio_OS.git). Authorized: normal commits and pushes to `develop`
after verification. Never: force push, destructive git, `main`, secrets, paid/external calls, deleting user data or projects.

## Completed and pushed (see `FINAL_IMPLEMENTATION_REPORT.md` for evidence)
WP1-WP7: audit, central authorization, audit integrity, legacy project transition, integer money (schema 18), encrypted backups
(DPAPI), real AI provider clients with bounded activation (schema 19; mock-tested only).
WP8: real Unity validation on a disposable game.
WP9: Studio Director plans (rule-based, AI-assisted proposals, human approval), outcome-based branching with bounded rework, checkpoints (schema 20).
WP10: dashboard completion (stored plans, outcomes, budget limits/reservations, backups, messages; role matrix tests).
WP11: Windows operations (start/stop/status/backup/restore scripts, INSTALLATION.md, real-script tests).
WP12: performance and reliability (regex DoS fix, thread-safe connection, race and crash tests, PERFORMANCE.md).

## Remaining, in order
WP12 performance and reliability - WP13 full test campaign -
WP14 documentation set - WP15 final regression, push, verification, final report.

## How to resume
1. `git fetch origin && git status` (expect clean and in sync with `origin/develop`).
2. Read `docs/FINAL_IMPLEMENTATION_REPORT.md` section 1 (status table) and continue with the first work package not marked implemented.
3. Full suite: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="src;." .venv\Scripts\python.exe -m pytest -q -p no:cacheprovider -rs` (about 10 min);
   browser suite: set `STUDIOOS_BROWSER_TESTS=1` and run `tests/browser`. Never import `studioos.dashboard.app` in a script.
4. Real-Unity validation (3 min, opt-in): `.venv\Scripts\python.exe -m tests.live.unity_real_game --workdir <new empty scratch folder>`.

---

# Earlier handover (written after Prompt 2 / Phases 6-8, kept unchanged for reference; superseded by the section above where they differ)

# Next Session Handover (after Prompt 2: Phases 6-8)

## Commit preparation: snapshot verification (verified)
Everything from Prompt 1 onwards was still uncommitted (HEAD `d450711` contains migrations 001-006 only), and several shared files mix
hunks from different prompts (`orchestrator.py`, `policy_manager.py`, `task_manager.py`, `memory_manager.py`, `models.py`, ...). To find
commit boundaries that leave a testable repository, cumulative snapshots (HEAD + groups, built with `git archive` in a temp directory,
tests on isolated temporary databases, no change to the repository) were run:

| Snapshot | Result | Cause of the failures |
|---|---|---|
| G1 platform foundation | 32 failed, 381 passed, 1 skipped (3m04s) | not regressions: tests and shared files need the orchestrator wiring that ships later (`StudioOrchestrator` has no `runtime`/`messaging`, lifecycle/memory/task managers have no identity/policy injected); one old test (`test_upgrade_from_phase1_schema_preserves_data`) builds its fixture as "all migrations except 006", which breaks as soon as 007-010 exist |
| G1-G5 (no orchestrator) | 100 failed, 62 errors, 413 passed, 2 skipped (4m21s) | the orchestrator imports 13 new modules; without it nothing is wired |
| G1-G6 (+ wiring) | 4 failed, 622 passed, 2 skipped (5m06s) | docs missing (acceptance x2, Unity docs test) and the dashboard localhost config missing |
| G1-G7 (+ dashboard) | 3 failed, 671 passed, 10 skipped (6m36s) | docs missing (acceptance x2: `agent_lifecycle_events undocumented`, gitignore check in a non-repo temp dir; Unity docs test: no `docs/UNITY_INTEGRATION.md`) |
| **Candidate commit 1** (everything except the 5 report docs and the 5 new browser/dashboard test files) | **632 passed, 2 skipped, 0 failed** (5m37s) | first self-consistent state |

Conclusion: backend, schema 007-012, wiring, dashboard, updated acceptance test and the documentation the tests read cannot be split into
passing intermediate commits at file level. Commit order used: (1) platform, production, Unity, project access, policy, dashboard, docs and
tests; (2) opt-in browser tests and the new dashboard tests (pure additions); (3) implementation reports, status and handover docs. Not
verified per commit: runs of the browser suite (only on the final tree).
**Database incident:** an import sweep of `studioos.dashboard.app` initialized the orchestrator on the default `data/studioos.db`
(479,232 -> 585,728 bytes; 14 agent definitions and 31 audit rows registered by startup; still no operators, projects or tasks). The
original backup `data/backups/studioos_precommit_20261106_144502.db` was not touched; a separate copy of the post-import database was saved as
`data/backups/studioos_postimport_20261106_155930.db` (integrity ok). Nothing database-related is tracked or staged.

## Pre-commit security review: task isolation (verified)
**Finding:** before this pass `TaskManager` was not project-aware: any verified operator (and any string actor) could read or mutate any
task of any project by id, and agents could touch tasks assigned to other agents. **Fixed at the service boundary**
(`TaskManager._authorize`), not in the dashboard:
- every mutating operation (create/update/priority/result/submit/assign/reassign/transition/dependencies/comment/deliverable/archive/delete/
  refresh/approval-requirement) verifies the principal, and in a **members-only** project also requires the global permission (humans)
  and the project role capability; review outcomes need the project `review` capability + `review_tasks`; dependency changes and
  assignment need `operate`; approval-requirement changes need project `admin` + `change_governance`;
- plain-string and missing actors are refused in members-only projects (the internal `refresh` default is now a system principal;
  delegation submits the sub-task as a system principal);
- an **agent** principal may only touch tasks assigned to itself, in members-only AND open projects;
- dependencies across projects are refused and audited; denials are audited (`project.access_denied`, `task.access_denied`);
- reads (`get_task, list_tasks, search, history, comments, deliverables, readiness, dependency_graph, waiting_approval`) are enforced
  **when a principal is passed** (the dashboard now always passes the signed-in one, and its all-projects task list no longer shows
  members-only tasks to non-members or signed-out visitors).
**Not fixed (remaining risks):**
1. Reads **without** a principal are trusted in-process infrastructure and are not checked (runtime, scheduler, workflows, the
   scheduler/director/memory reads documented earlier).
2. Legacy `open` projects keep global-permission-only behaviour **and still accept plain-string actors**; only the agent own-task rule applies.
3. `TaskManager` enforces through `ProjectAccess` directly, not through `PolicyManager` rules, so this is *not* centralization.
4. Other services are still not project-aware (see the inventory in `GOVERNANCE.md`).
5. Untracked `check.bat` and `requirement.bat` (environment-check scripts, predate this work, no secrets) are not part of the app: decide
   whether to commit them.

- **Backup first:** `data/studioos.db` existed (479,232 bytes; no operators, projects or tasks: it was created empty by an earlier health
  check run against the default path). Backed up with SQLite's backup API (source opened read-only) to
  `data/backups/studioos_precommit_20261106_144502.db` (git-ignored): 479,232 bytes, `integrity_check` ok, 0 FK violations, schema 012.
  The original was not modified (size and timestamp unchanged; integrity ok after all test runs).
- **Results:** full suite `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="src;." .venv\Scripts\python.exe -m pytest -q -p no:cacheprovider -rs` ->
  **674 passed, 10 skipped, 0 failed** (6m29s); skips = 8 opt-in browser tests + 2 symlink tests. Browser suite (`STUDIOOS_BROWSER_TESTS=1`,
  Chrome 156.0.8078.81) -> **8 passed**. New tests: 18 in `tests/security/test_task_isolation.py`, 1 in `test_dashboard_continuation.py`.
  Disabling `TaskManager._authorize` makes 14 of the 18 isolation tests fail (the other 4 are positive-path tests), so the tests do detect a bypass.

## Defect-fix audit (previous)
- **Compiler-log defect:** `ingest_compiler_log()` was inspected; in the current code the aggregation runs *before* the return and the result
  already carries `errors, warnings, error_count, warning_count, by_category, other_error_lines, marker`. The described early-return defect
  was **not present** in this tree. The behaviour was nevertheless pinned with 10 new tests (`tests/unit/test_compiler_log.py`): known
  categories, unknown codes, warnings vs errors, failure/success markers, failure-beats-success (either order), no marker = unknown (never
  success), limits truncate lists but not totals.
- **Gap found and fixed:** `Scheduler.preview` and `Director.plan_objective` took no principal, so project membership was not enforceable on
  those reads. They now accept an optional principal (`production.view`); the dashboard passes the signed-in principal. Without a principal
  they stay trusted in-process infrastructure (documented in `GOVERNANCE.md`).
- **New tests** (`tests/security/test_audit_gaps.py`, 9): scheduler/director membership, run/instantiate denied to outsiders, viewers, agents and
  unauthenticated callers, autonomous tick limits, no automatic re-run of interrupted work, abandonment needs confirmation and writes an
  `execution.abandoned` audit record, retry limit with non-idempotent confirmation, recovery needs project roles, provider readiness/audit/
  refusals contain no key, activation refused while no client exists.
- **Static check** (AST script, no linters installed): no unreachable statements, no constant conditions in src; 31 unused imports (11 in src, 20 in tests) and 16
  pre-existing broad `pytest.raises(Exception)` in older tests are reported but not changed (one in a test I own was narrowed).
- **Results:** full suite `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="src;." .venv\Scripts\python.exe -m pytest -q -p no:cacheprovider -rs`
  -> **655 passed, 10 skipped, 0 failed** (6m22s); skips = 8 opt-in browser tests + 2 symlink tests (symlinks not permitted here).
  Browser suite (`STUDIOOS_BROWSER_TESTS=1`, Chrome 156.0.8078.81, headless, DevTools protocol) -> **8 passed** (1m30s).
  Health check on a temporary database: integrity ok, foreign_keys on, schema 12 / latest 12, 0 FK violations, 14 agent definitions, exit 0;
  46 tables + 1 FTS virtual table (+ FTS shadow tables), 55 triggers. Migration 012 verified on a fresh and a populated schema-10 database.
- Still open: real Unity 2022.3 not run; service-local checks not routed through `PolicyManager`; `TaskManager` enforced only for members-only projects (open projects legacy); no real AI provider.

## Continuation update (previous)
## Test result (continuation, measured)
Default suite, exact command: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="src;." .venv\Scripts\python.exe -m pytest -q -p no:cacheprovider -rs`
-> **636 passed, 10 skipped, 0 failed** (6m13s). Skips: 8 opt-in real-browser tests (`STUDIOOS_BROWSER_TESTS` not set) and 2 symlink
tests (this machine cannot create symlinks; the junction variants ran).
Browser suite, exact command: `set STUDIOOS_BROWSER_TESTS=1` then `... -m pytest tests/browser -q -p no:cacheprovider -rs`
-> **8 passed** (1m30s, headless Chrome over the DevTools protocol against the real server).
Schema 12 (47 tables, 55 triggers); health check on a temp database all OK (14 agents, 0 FK violations). Coverage not measured.

**What changed:** project membership (migration 012), policy-enforced provider/filesystem/git/record_build/project-status/memory-read,
Scheduler and Studio Director page, full Memory page, recovery hardening, Unity build/asset validation and classification, provider
activation gate (refuses), opt-in real-browser tests. Breaking changes: string identities refused by several services; `unity_validate/
inspect` need a principal; Unity runs need a task; new projects are members-only.
**Start:** `scripts\setup.bat`, `operator-add`, `scripts\run_dashboard.bat` (localhost only). **Browser tests:** `set STUDIOOS_BROWSER_TESTS=1`
then `pytest tests/browser`.
**Remaining:** run against a real Unity 2022.3 project; route the service-local checks (list in `GOVERNANCE.md`) through `PolicyManager`;
migrate legacy `open` projects to members-only and route task checks through `PolicyManager` rules; UI for budget reservations/limits; a real, authorized AI provider
behind the activation gate; commit in slices and enable branch protection on `main`.

## Verification pass (previous)
Latest full run: **563 passed, 2 skipped (symlink privilege), 0 failed**. Details, defects found and fixes: `PHASE_STATUS.md`
("Verification pass"). Rules introduced: Unity runs need a task; editor allowlist; verified principal for asset changes.
Remaining planned implementation is unchanged from the Prompt 2 list below.

## Prompt 2 update (Phases 6-8)
**Status:** Phase 6 PARTIALLY COMPLETE, Phase 7 PARTIALLY COMPLETE, Phase 8 PARTIALLY COMPLETE (details and gaps: `PHASE_STATUS.md`).
Schema 11, 45 tables. Everything from Prompts 1 and 2 is **uncommitted** on `develop`.

## Test result (measured 2026-11-06, full run after Phases 6-8)
`pytest -q`: **526 passed, 1 skipped, 0 failed, 0 errors** in 4m43s (Prompt 1 baseline: 443 passed, 1 skipped).

| Directory | Tests |
|---|---|
| `tests/unit` | 232 |
| `tests/integration` | 76 |
| `tests/security` | 206 |
| `tests/acceptance` | 13 |

The 1 skip is the symlink-escape test (needs a privilege this machine lacks). An earlier run in this session had 3, then 1,
failures that were fixed (stale doc/test expectations, one cross-test cache dependency in a new test); the number above is the
final run. Coverage not measured. Not tested: a real browser, a real Unity editor, any real AI provider.

**Operational:** ten dashboard pages; project profile/milestones/modes; Unity registry, inspection, asset manifest, C# inventory;
deliverables with versions and human review; seven quality gates; release preparation (never publishes); recovery service;
35-stage `RPG_STUDIO_PIPELINE`; Director plan/monitor/report.
**Incomplete:** real Unity/browser/AI never exercised; scheduler/director/recovery/reservations have no UI; no daemon for
`autonomous_tick`; no per-project operator ACL; memory UI lacks supersede/conflicts.

**How to (details in `OPERATIONS.md`):** start = `scripts\setup.bat`, `operator-add`, `scripts\run_dashboard.bat` (localhost only). Create a
project = Projects page. Register Unity = Production and Unity -> path inside `STUDIOOS_UNITY_ROOTS`. Run a workflow = Director plan ->
instantiate -> `scheduler.run`. Review a deliverable = Production and Unity -> Deliverables. QA results = Builds and tests / gates.
Prepare a release = Release tab, then decide the approval in Governance and Approvals.
**Needs configuration:** `STUDIOOS_UNITY_EDITOR_PATH` + `STUDIOOS_UNITY_EXECUTION_ENABLED=true` for any Unity run.
**Still needs a human:** every approval, review, release clearance, budget action, mode widening (owner), sign-offs, anything external.

```python
o = StudioOrchestrator.from_settings(); me = o.identity.authenticate("YourName", "<passphrase>")
p = o.tasks.create_project("My RPG"); o.projects.update_profile(p.id, me, genre="RPG")
plan = o.director.plan_objective(p.id, "studio pipeline", "RPG_STUDIO_PIPELINE", {"has_audio": False})
run = o.director.instantiate(plan, me, mode="manual_execution"); o.director.prepare_approval_requests(run.id)
o.scheduler.run(p.id, me, limit=1)                       # output goes to human review
o.unity_registry.register(p.id, r"C:\path\inside\unity_roots\MyGame", me); o.unity_registry.inspect(p.id, me)
d = o.deliverables.create(p.id, "game_design_document", "GDD", me, content="..."); o.deliverables.submit(d.id, me)
o.quality.evaluate(p.id, "design_completeness", me); rp = o.releases.create(p.id, "0.1.0", me); o.releases.readiness(rp.id)
```

**Suggested Prompt 3:** run against a real Unity 2022.3 project and fix what that reveals; browser-level dashboard test; UI for
scheduler/director/recovery/memory conflicts; per-project operator membership; a real, authorized AI provider behind `AIProvider`;
routing the remaining policy rules through `PolicyManager.enforce`; commit in logical slices and enable branch protection on `main`.

## State (Prompt 1)
Phases 2-5 are implemented on `develop`, **uncommitted** (review, then commit when you decide). Statuses: Phase 2 COMPLETE,
Phase 3 PARTIALLY COMPLETE, Phase 4 PARTIALLY COMPLETE, Phase 5 COMPLETE - exact gaps in `docs/PHASE_STATUS.md`.

## Test result (measured 2026-11-06, full run)
`pytest -q`: **443 passed, 1 skipped, 0 failed, 0 errors** in 3m13s (baseline before this work: 336 passed, 1 skipped).

| Directory | Tests |
|---|---|
| `tests/unit` | 175 |
| `tests/integration` | 51 |
| `tests/security` | 205 |
| `tests/acceptance` | 13 |

The 1 skip is the symlink-escape test (needs a privilege this machine lacks); an NTFS junction escape test ran and passed.
Coverage was not measured (`pytest-cov` is not installed and installs are not permitted).

## Resume in 10 minutes
1. `scripts\setup.bat`; your dev DB (`data/studioos.db`, git-ignored) migrates to schema 10 on first start.
2. Create the first owner if none exists: `set PYTHONPATH=src` then
   `.venv\Scripts\python.exe -m studioos.studio.main operator-add YourName`.
3. `scripts\health_check.bat` (expects schema 10), then `scripts\run_tests.bat` (about 3 minutes).
4. Read `CLAUDE.md` (rules), `docs/PHASE_STATUS.md` (gaps), `docs/SECURITY_REVIEW.md` (open issues).

## Configuration
`.env.example` lists every variable. New in this prompt: `STUDIOOS_LOCAL_MODEL_ENDPOINT` (reserved, no client) and
`STUDIOOS_SPEND_OWNER_THRESHOLD` (default 1000; larger spend/budget-change approvals need an owner). CLI sign-in uses
`STUDIOOS_OPERATOR` / hidden prompts (never store passphrases in files). No API key is needed or used.

## Using the new features (Python; no CLI/dashboard front end yet)
```python
from studioos.studio.orchestrator import StudioOrchestrator
o = StudioOrchestrator.from_settings()                      # bootstraps + recovers after restart
me = o.identity.authenticate("YourName", "<passphrase>")    # a verified human principal
p = o.tasks.create_project("My RPG")
plan = o.director.plan_objective(p.id, "Ship a cozy RPG to Steam")   # rule-based plan (creates nothing)
run = o.director.instantiate(plan, me, mode="manual_execution")     # creates tasks via the workflow engine
o.director.prepare_approval_requests(run.id)                         # files PENDING approvals for gated stages
o.scheduler.plan(p.id)                                               # eligibility + recorded reasons
o.scheduler.run(p.id, me, provider="deterministic", limit=1)         # sequential, bounded; output goes to REVIEW
o.director.monitor(p.id)                                             # blockers, escalations, recommendations
o.budget.reserve(...); o.budget.add_actual(...); o.budget.report(p.id)
o.memory.create(...); o.memory.retrieve(project_id=p.id, keyword="dragon"); o.memory.conflict_report(p.id)
```

## Where things are
Per-area docs: `AGENT_WORKFORCE.md`, `TASK_MANAGEMENT.md`, `WORKFLOW_ENGINE.md`, `GOVERNANCE.md`, `BUDGET_MANAGEMENT.md`,
`STUDIO_MEMORY.md`, `DATABASE.md`, `TESTING.md`. Composition root: `studio/orchestrator.py`. Tests for this work:
`tests/unit/{test_agent_workforce,test_task_orchestration,test_memory_ii,test_migrations_upgrade}.py`,
`tests/security/test_governance_ii.py` (+ the unchanged Phase 1.1 security suites).

## Gotchas
* A table rebuild migration needs the `-- migration: foreign_keys=off` header; test it on a populated older DB.
* A new `STUDIOOS_*` variable must appear in `.env.example`; a new table must appear in `ARCHITECTURE.md` with the right count
  (acceptance tests check both; FTS5 shadow tables `memory_fts_*` are excluded).
* `MemoryManager.trust` is a derived legacy field; authority is `verification_status`.
* Agent principals are issued with `orch.agent_principal(id)` and only for **active** agents; issue them before pausing in tests.
* Use `;` between `PYTHONPATH` entries on Windows (`src;.`).
* Do not rename `dashboard/views` to `pages`.

## Recommended next steps (Prompt 2)
1. **Close the Phase 3/4 gaps:** route `provider.use`, `filesystem.read`, `git.operate`, `unity.record_build`, `project.modify` and
   `data.read_memory` through `PolicyManager.enforce`; decide whether runtime outcome-based workflow branching is wanted.
2. **Dashboard/CLI front ends** for the scheduler, director, comments/deliverables, dependency graph, reservations and category limits,
   memory supersede/conflicts, agent runtime history - each action through the same governed services.
3. **A real, supported AI provider** (only if API access and budget are authorized): implement behind `AIProvider`, register
   handlers **process-isolated**, record reported usage into the budget as API-category expenditure with its own approval path, and
   require an approved `external_api_activation` to enable it.
4. **Identity hardening** (OS-user/SSO binding, separate agent process) to close the in-process trust boundary.
5. **Operational:** a CLI for `abandon` and recovery reports, scheduled backups, coverage measurement (needs `pytest-cov` and install
   permission), a browser-level XSS check, dependency/secret scanning in CI.
6. Commit this work (suggested split: migrations+core, workforce, orchestration, governance, memory, tests+docs) and enable GitHub
   branch protection on `main`.

## Phase 9 handover (latest)
**What changed:** central project-action policy (`PROJECT_ACTIONS`), `None` = anonymous and infrastructure views, project-isolated
workflows/memory/approvals/reports, audit hash chain + correlation ids + session registry (013), money guards (014), provider project
grants (015), audit indexes (016), three new dashboard pages, controlled open -> members transition, real-Unity probe validation.
**Breaking changes:** principal-less reads of members-only projects are refused (use a principal or `for_component(...)`); human-name
strings are refused as approval requesters; `lifecycle.transition` has no `trusted` argument; a studio owner needs project-admin
membership to change gates / execution mode / provider grants; nobody can change their own role or deactivate themself.
**Start:** see `OPERATIONAL_RUNBOOK.md`. Back up before upgrading (migrations 013-016).
**Remaining:** see `PHASE_9_IMPLEMENTATION_REPORT.md` sections 18-19 (Phase 10 recommendations).
