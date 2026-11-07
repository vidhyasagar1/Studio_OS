# Phase Status

## Current status (final completion campaign)
The per-feature table with its evidence is in `PROJECT_STATUS.md` and `FINAL_IMPLEMENTATION_REPORT.md`. In short: phases 1-9 are implemented
and tested; the campaign added integer money (schema 18), encrypted backups, provider clients (mock-tested), real-Unity validation on a
disposable game, Studio Director plans and branching (schema 20), a completed dashboard, Windows operations, and measured performance and
reliability fixes. Everything below this section is the **historical** record of Prompts 1-2 (Phases 2-8) and is kept unchanged; where it
says "uncommitted", "no real AI provider" or "REAL money columns", the statement was true then and is superseded by the files above.

---

# Historical record: Phase Status (Prompts 1 and 2: Phases 2-8)

Updated 2026-11-06. Branch `develop`, **uncommitted** (nothing was committed or pushed by this work).
Status values: COMPLETE, PARTIALLY COMPLETE, BLOCKED, NOT STARTED. A phase is COMPLETE only when every acceptance
criterion has evidence **and** no specified capability is knowingly missing.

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

| Phase | Status | One-line reason |
|---|---|---|
| Security precondition (Phase 1.1 re-verification) | COMPLETE with one PARTIAL item | 8 of 9 verified by regression tests; thread-timeout limit documented (`SECURITY_REVIEW.md`) |
| 2 AI Workforce | **COMPLETE** | all acceptance criteria evidenced; providers are interfaces + deterministic/manual only (as specified) |
| 3 Task and Workflow Orchestration | **PARTIALLY COMPLETE** | acceptance criteria met; some specified capabilities are deliberately reduced (listed below) |
| 4 Studio Governance | **PARTIALLY COMPLETE** | acceptance criteria met; policy engine is not yet the single enforcement point |
| 5 Studio Memory | **COMPLETE** | all acceptance criteria evidenced; documented limits only |
| 6 Streamlit Studio Dashboard | **PARTIALLY COMPLETE** | all 10 pages work on empty/seeded data; not browser-verified; some features API-only |
| 7 Unity Integration | **PARTIALLY COMPLETE** | everything tested on synthetic projects with a fake editor; real Unity never run |
| 8 Autonomous Studio | **PARTIALLY COMPLETE** | bounded local machinery works; Director is rule-based, no real AI, no daemon |

# Commit preparation: snapshot verification (verified)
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

# Pre-commit security review: task isolation (verified)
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

# Defect-fix audit (verified)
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

# Continuation (policy, access control, dashboard, recovery, Unity, provider readiness)

## Test result (continuation, measured)
Default suite, exact command: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="src;." .venv\Scripts\python.exe -m pytest -q -p no:cacheprovider -rs`
-> **636 passed, 10 skipped, 0 failed** (6m13s). Skips: 8 opt-in real-browser tests (`STUDIOOS_BROWSER_TESTS` not set) and 2 symlink
tests (this machine cannot create symlinks; the junction variants ran).
Browser suite, exact command: `set STUDIOOS_BROWSER_TESTS=1` then `... -m pytest tests/browser -q -p no:cacheprovider -rs`
-> **8 passed** (1m30s, headless Chrome over the DevTools protocol against the real server).
Schema 12 (47 tables, 55 triggers); health check on a temp database all OK (14 agents, 0 FK violations). Coverage not measured.

Baseline note: the "fresh baseline" run was disturbed by concurrent edits, so the baseline is the immediately preceding clean full run
(563 passed, 2 skipped).

| Area | Status | Evidence / remaining gap |
|---|---|---|
| Phase 3 orchestration | PARTIALLY COMPLETE | dashboard gaps closed (plan, workflow create/run, scheduler preview, eligible/blocked, history, assignment, failures, retry, resume, cancel); still missing: outcome-based workflow branching, concurrency, AI-based Director |
| Phase 4 governance | PARTIALLY COMPLETE | provider.use, filesystem.read, git.operate, unity.record_build, project.modify, data.read_memory and the production rules are now enforced (`test_policy_enforcement.py`); approvals, agent lifecycle, memory writes/verification, task review, attestation, workflow controls, operators and settings are still service-local (inventory in `GOVERNANCE.md`) |
| Per-project authorization | COMPLETE for the covered services (`test_project_access.py`, 18 tests) | five roles, audited membership, studio admin separate, agents scoped to open tasks; gaps: legacy projects stay `open`, `TaskManager` task operations are not project-aware |
| Phase 6 dashboard | PARTIALLY COMPLETE | 11 pages incl. Scheduler/Director and full Memory page; real-browser verified (8 scenarios); gaps: no UI to create budget reservations/category limits, one browser only, no visual/accessibility review |
| Phase 7 Unity | PARTIALLY COMPLETE | build-config + asset validation, diagnostic classification, failure markers, failing-test details, restart recovery; **synthetic projects and a stand-in editor only: real Unity 2022.3 integration is NOT verified** |
| Phase 8 autonomous studio | PARTIALLY COMPLETE | recovery hardening (checkpoint validation, partial-work detection, inspect, resume, bounded retries, no repeat of non-idempotent work, no daemon); Director still rule-based, no real AI provider |
| AI provider readiness | COMPLETE as an interface | readiness checklist, activation request (two critical approvals), refusal that consumes nothing, usage recording; **no client exists, nothing can be activated** |
| Browser security testing | COMPLETE for the 8 scenarios listed in `DASHBOARD.md`; opt-in | skipped unless STUDIOOS_BROWSER_TESTS=1 |

# Verification pass (after Prompt 2, before further features)

Command: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="src;." .venv\Scripts\python.exe -m pytest -q -p no:cacheprovider -rs`
Result: **563 passed, 2 skipped, 0 failed** (5m04s). Skips: both need symlink creation, which this machine does not permit
(`tests/security/test_filesystem.py:110`, `tests/unit/test_verification_unity.py:321`). The NTFS **junction** variants of the same
escapes ran and passed. Health check on a temp database: all OK, schema 11, 14 agent definitions, 0 FK violations.
New file: `tests/unit/test_verification_unity.py` (38 tests).

| Area | Verified | Defects found and fixed |
|---|---|---|
| Migration 011 | applies to a fresh DB; upgrades a populated schema-10 DB with every row of 11 tables unchanged; defaults for old projects; FK check/integrity clean; FKs and index exist and FK violations are rejected; a failing 012 leaves version 11 and no partial table; re-running applies nothing and duplicates nothing; one `011_production` row; real version = 11 = 11 files | none in the migration. Added triggers: a finished `unity_runs` row is immutable and undeletable (a failed build could previously be edited to "succeeded" with raw SQL) |
| C# inspector | empty/whitespace, namespaces, classes, interfaces, structs, enums, methods, fields, nested classes, multi-line generic declarations with constraints, comments and strings (regular, verbatim multi-line, interpolated, char) with misleading keywords, unterminated comment/string, Unicode identifiers, malformed and binary input, catastrophic-backtracking inputs (all < 10s together), files over 1 MB skipped, code never executed (module imports nothing capable of it; hostile payload leaves no side effect) | parser rewritten: comment/string handling was order-dependent (a `//` inside a string swallowed the rest of the line); declarations after `{ } ;` on one line, methods without modifiers, multi-line parameters and bases, generics were missed |
| Unity registry | valid registration; outside root; `..`, UNC, device, relative, ADS paths; missing dir; wrong structure (only Assets, only ProjectSettings, a file); garbage version; overlap; junction registration and a junction inside a project; asset import through a junction; isolation between projects | **inspection followed NTFS junctions** (`os.walk` does not treat them as links): a junction inside a Unity project could pull outside files into the inventory. Fixed with a junction-aware walk |
| Runner | `shell=False` (spied on Popen), list argv, stdin closed, cwd = the run directory under the evidence root; output captured; executable allowlist (name, absolute, exists, regular file, not inside project/evidence/import folders); injection attempts in target/platform/configuration rejected; timeout kills the process (checked with tasklist); disabled by default; non-zero exit, missing log, empty/missing output, timeout and launch failure are never "succeeded"; finished runs immutable | the editor path was not allowlisted at all (now name + location rules); audit entries for runs used a plain name so `actor_verified` was false (now the verified principal) |
| Integration | every register/inspect/asset/execute call goes through `PolicyManager.enforce` (spied) and a denial stops each one; unverified, viewer, agent and forged principals refused; every run needs a task of the same open project (**new rule**), and has project, task and start/result audit events with task id | asset planning and status changes accepted plain-string actors; they now need a verified principal |

Behaviour changes made by this pass: Unity runs now **require a task**; the editor must be named `Unity.exe`/`unity` and live outside
project/evidence/import folders; asset operations need a verified principal; the dashboard run buttons ask for the task.
Still true: real Unity was never launched; only the Windows64 target exists; regex C# inspection is advisory (see
`UNITY_INTEGRATION.md`); the symlink variants did not run on this machine.

# Prompt 2 phases (6-8)

## Test result (measured 2026-11-06, full run after Phases 6-8)
`pytest -q`: **526 passed, 1 skipped, 0 failed, 0 errors** in 4m43s (before the verification pass; see below for 563) (Prompt 1 baseline: 443 passed, 1 skipped).

| Directory | Tests |
|---|---|
| `tests/unit` | 232 |
| `tests/integration` | 76 |
| `tests/security` | 206 |
| `tests/acceptance` | 13 |

The 1 skip is the symlink-escape test (needs a privilege this machine lacks). An earlier run in this session had 3, then 1,
failures that were fixed (stale doc/test expectations, one cross-test cache dependency in a new test); the number above is the
final run. Coverage not measured. Not tested: a real browser, a real Unity editor, any real AI provider.

## Pre-implementation audit (Prompt 1 verification)
Repository read, not assumed: branch `develop`, HEAD `d450711`, Prompt 1 work uncommitted. Baseline before any change: 443 passed,
1 skipped. Operational and test-covered: 14-agent registry and lifecycle, provider abstraction (external API disabled), tasks,
workflows, approvals, budget, audit, memory with isolation, verified-human identity. Health check OK (schema 10 then). No critical
governance or security defect blocked Prompt 2; the known open items (in-process trust boundary, evaluate-only policy rules) were
carried forward, not enabled around. **One new security finding was fixed:** the dashboard was started without an address, so
Streamlit listened on all network interfaces although the docs said localhost only (now `address = "localhost"` in
`.streamlit/config.toml` and `--server.address localhost` in both launch scripts; regression test added).

## Phase 6 - Dashboard: PARTIALLY COMPLETE
| Criterion | Evidence |
|---|---|
| All 10 pages render | `test_dashboard_phase6.py::test_each_page_renders_empty_seeded_and_read_only` (3 situations x 10 pages), nav test |
| Work with empty and seeded databases | same + existing `test_dashboard.py` demo-data tests |
| Real data displayed | `test_overview_shows_real_numbers_not_placeholders`; `studio/insights.py` computes from stored rows only |
| Forms validate | service-level validation tests (profile, milestone, deliverable, release version, paths) |
| Service-layer authorization from the UI | registration refused outside roots, viewer gets no action buttons, approve records the verified reviewer |
| Navigation works | the real `app.py` starts (AppTest) and declares the ten pages |
| Dashboard health check | `scripts\health_check.bat` + app start check; Streamlit `/_stcore/health` returned 200 |
| No HTML injection | hostile-payload suite extended to production, reports, overview, projects, agents pages |
Gaps: **not verified in a real browser** (none available; HTTP 200 only); memory page has no supersede/conflict-resolution UI;
scheduler, director, recovery, reservations and category limits have no UI (Python API); no file-upload widgets (paths are typed).

## Phase 7 - Unity: PARTIALLY COMPLETE
| Criterion | Evidence |
|---|---|
| Registration, path restriction, version detection | `test_unity_phase7.py` (outside root, `..`, relative, non-Unity, overlap, role/agent/string denial, missing folder, wrong version) |
| Inspection, scene/asset manifests, C# inventory | inspection test with tree-hash proof of read-only; csharp tests (labelled basic) |
| Safe subprocess handling | argv shape test, allowlist rejections, no-`shell=True` source test, timeout kill test, disabled-by-default tests |
| Build/test results recorded | fake-editor runs: success, no-output, compiler errors, non-zero, timeout, tests ok/fail/no-XML |
| Failure handling, no unrelated project modified | evidence_missing/failed/timed_out statuses; run output only under evidence root; neighbouring project rejected for assets |
Gaps: synthetic projects and a fake editor only (**no real Unity editor was run**); only the Windows64 target; no `-executeMethod`;
regex C# analysis; Steam upload not implemented.

## Phase 8 - Autonomous Studio: PARTIALLY COMPLETE
| Criterion | Evidence |
|---|---|
| Director generates plans | structured plan with context, hours, cost proposal, collaboration map (`test_director_plan_context_cost_and_collaboration_map`) |
| Multi-agent delegation | 35-stage pipeline with 14 owners; hand-offs via dependencies; end-to-end run test |
| Workflow orchestration | `test_end_to_end_pipeline_run_with_deterministic_provider_and_human_gates` |
| Project isolation | `test_multi_project_isolation_across_every_production_surface`, context/asset/deliverable/release isolation tests |
| Deliverables versioned | versions, review history, immutability, frozen approved content tests |
| Quality gates | 7 gates, measurable criteria, evidence-based tests |
| QA evidence linked | `unity_runs` (task_id, project), deliverables (task link, same project), release attach rules |
| Release readiness | blockers listed; candidate refused until clear; critical approval; publish always denied |
| Restricted actions need verified human approval | release/gate/review/mode tests |
| Recovery after failure | classification, bounded retry, idempotency check, stalled detection, checkpoints, cancel, restart recovery |
| All operations auditable | audit assertions throughout (project_id, result, verified actor) |
Gaps: Director is keyword/rule based (no objective understanding, placeholder effort/cost); no real AI provider so stage output is
canned; `bounded_local` needs a person or OS scheduler to call `autonomous_tick` (no daemon); sequential only; checkpoints are
records, there is no automatic resume of partial work; per-project operator access control is absent; Steam preparation is a
checklist foundation, not an integration.

## Features by state
Fully operational: dashboard pages, project profile/milestones, Unity registry/inspection/assets, deliverables, gates, release
preparation, recovery, audit. Partially implemented: Director, bounded autonomy, memory UI. Planning-only: Director plans, rough
estimates. Disabled: Unity execution (until configured), external API/local model, publishing, spending, external communication.
Dependent on external configuration: Unity editor path and enable flag, `.env` roots.

# Prompt 1 phases (2-5)

## Phase 2 - AI Workforce: COMPLETE
| Acceptance criterion | Evidence |
|---|---|
| All 14 agents load | `test_agent_workforce::test_all_14_agents_have_every_required_attribute` (names match the spec) |
| Invalid YAML is rejected with understandable errors | `test_invalid_definitions_fail_with_understandable_errors` (8 fields), `test_empty_lists_and_forbidden_permissions_are_rejected` |
| Lifecycle transitions work, invalid ones rejected | `test_lifecycle_transition_table_is_enforced` (8 valid + 8 invalid), CAS test, history test |
| Permission checks work | `test_restoring_capability_*`, `test_agents_cannot_change_any_lifecycle_state`, runtime/caller tests |
| Agent versions recorded | `test_versions_are_recorded_once_per_distinct_definition` |
| Execution contracts validated | `test_runtime_runs_a_task_and_records_the_full_contract`, output-validation test |
| Mock provider tests pass | probe/crash/leaky test providers, deterministic provider |
| Disabled external providers cannot execute | `test_unavailable_providers_cannot_execute_and_are_never_called` |
| Agent-to-agent communication recorded | messaging tests (threads, audit, append-only, boundaries, delegation) |
| All tests pass | see summary above |

Implemented: registry, discovery, metadata, capabilities, instructions, versioning, activation/deactivation/pause/resume,
health, permissions, execution history, validation; lifecycle; provider-independent execution contract; provider statuses;
messaging. **Scope notes:** "approved external API" and "local model" providers are **interface slots only**
(`DISABLED` / `NOT_CONFIGURED`); no real model is called anywhere; token/cost data is only what a provider returns.

## Phase 3 - Orchestration: PARTIALLY COMPLETE
| Acceptance criterion | Evidence |
|---|---|
| Task lifecycle works | `test_tasks.py`, `test_task_orchestration.py` |
| Task history persistent | `test_task_history_comments_and_deliverables_persist_across_restart` (file DB) |
| Dependencies enforced; cycles rejected | `test_tasks.py` (cycle/cross-project/unmet), readiness/graph test |
| Workflow execution works | scheduler runs, `test_workflows.py`, `GAME_PRODUCTION` tests |
| Workflow recovery works | retry/recover tests + `test_runs_recover_after_a_restart` |
| Scheduler prevents duplicate execution | `test_run_executes_sequentially_never_twice_*`, revision test |
| Approval gates remain enforced | gated scheduler test, `test_gate_bypass.py` |
| Studio Director produces a structured plan | `test_plan_objective_produces_a_structured_reviewable_plan` |
| Failure and recovery scenarios tested | crash/abandon/restart tests |

**Gaps vs the specification (why not COMPLETE):**
1. Task state vocabulary differs from the prompt's list: WAITING_APPROVAL is a derived view and ARCHIVED a flag (mapping in
   `TASK_MANAGEMENT.md`); no new states were added.
2. "Conditional transitions" are implemented as conditional **stages** decided at initialization, not outcome-based branching at
   runtime.
3. Concurrency is strictly sequential (permitted by the prompt; no bounded concurrency was introduced).
4. The Studio Director is rule-based keyword planning, not objective understanding by a model.
5. No dashboard UI for the scheduler, director, comments, deliverables or the dependency graph (data is available).

## Phase 4 - Governance: PARTIALLY COMPLETE
| Acceptance criterion | Evidence |
|---|---|
| Approval workflow works | `test_governance.py`, `test_governance_ii.py` |
| Human identity verified; impersonation rejected | `test_identity.py` and every governed-operation test |
| Budget limits enforced | `test_budget_controls.py`, reservations/limits tests |
| Actual expenditure auditable | ledger fields + audit tests, `report()` |
| Policy checks centralized | **partly**: default-deny engine with 15 rules; 4 wired services; the rest evaluate-only |
| Audit persistent; protected from modification | append-only triggers; `test_audit_records_project_result_actor_and_resource` |
| Unauthorized changes rejected | immutability / tamper tests |
| Regression tests cover previous vulnerabilities | `tests/security/` (Phase 1.1 suites unchanged and passing) |

**Gaps:** policy enforcement is not yet routed through `PolicyManager.enforce` everywhere (`GOVERNANCE.md` table); approval types
for external API activation / data transfer / communication exist but no feature consumes them (the features do not exist);
approval "thresholds" are an owner-level spend threshold only; "allocated budget" is the sum of category limits; no dashboard UI
for reservations/limits.

## Phase 5 - Memory: COMPLETE
| Acceptance criterion | Evidence |
|---|---|
| Three scopes work | `test_memory.py`, `test_memory_ii.py` |
| Versioning works; provenance preserved | version history immutability test, provenance assertions |
| Human verification protected | `test_verified_entries_cannot_be_changed_*`, review/verify authority tests |
| Agent memory cannot impersonate human knowledge | `test_agents_can_propose_but_never_certify_or_impersonate`, context test |
| Project isolation works | `test_project_and_agent_isolation_in_retrieval`, related-task boundary |
| Search and retrieval work | FTS ranking/prefix/filter tests, injection tests |
| Conflicts detectable | conflict detection/report/resolve/dismiss tests |
| Memory history auditable | verification events + audit tests |

**Limits:** no grant mechanism for deliberate cross-project access (denied outright); semantic retrieval is an interface only;
`human_verified` is protected from rewrites but not from being assigned by raw SQL; dashboard lacks supersede/conflict/FTS UI.

## What is NOT operational (do not rely on it)
Any real AI execution; external API / local model providers; publishing and external communication; automatic task completion;
the Studio Director's understanding of free-form objectives; dashboard control of the scheduler, director, messaging,
reservations, limits, conflicts.

# Phase 9: security, governance and operational readiness (verified)
| Area | Status | Evidence / remaining gap |
|---|---|---|
| Central policy enforcement | PARTIALLY COMPLETE | 27 domain rules + 23 project actions decided centrally (one real denial per action key tested); agent lifecycle, attestation, operator/settings administration, definition registration remain service-local |
| Project-level security | PARTIALLY COMPLETE | tasks, workflows, memory, approvals, reports, production, Unity, budget, provider grants isolated; fine-grained matrix; `None` = anonymous; legacy `open` projects remain until transitioned (controlled, audited, atomic transition implemented) |
| Operator and membership administration | COMPLETE for the specified operations | create/disable/re-enable/role change/inspect/sessions/membership, self-change and last-owner guards, all audited |
| Approvals and budget | COMPLETE for the specified controls | separation of duties, verified requesters, expiry/single use, exact minor-unit arithmetic, DB money guards; money columns still `REAL` |
| Audit and security | COMPLETE for the specified controls (with documented limits) | hash chain + verifier + health check, correlation ids, key-based secret redaction, session registry |
| Memory security | COMPLETE | project isolation, trust from principal, IDOR-safe reads |
| Recovery | COMPLETE for the specified tests | atomic resume, no automatic repeat of uncertain work, DB-interruption, repeated-request and restart tests |
| Dashboard governance UI | COMPLETE | Security and Access, Governance Overview, System Health; backend-enforced; real-browser role-restriction test |
| Unity validation | PARTIALLY COMPLETE | real Unity 2022.3.28f1 on a minimal probe project (build + error classification); no real game project |
| AI provider readiness | COMPLETE as an interface | capabilities, health, cost estimate, bounded retry, project grants; nothing activated |
| Performance | MEASURED | one regression of my own caught; indexes added (migration 016) |
