# Final System Architecture (after Phases 1-8)

Modular monolith: one Python process, one SQLite database (schema 17, 51 tables, 71 triggers), Streamlit dashboard + CLI over the
same services. Composition root: `StudioOrchestrator` (`studio/orchestrator.py`).

```
        Streamlit dashboard (10 pages)            CLI
                   \                              /
                    StudioOrchestrator
 identity -> policy (default deny) -> services (every write in core.database.transaction)
   agents: registry, lifecycle, runtime, messaging, execution adapter -> providers (deterministic | claude_assisted;
                                                       external_api DISABLED; local_model NOT_CONFIGURED)
   tasks, workflows (3 definitions incl. 35-stage RPG_STUDIO_PIPELINE), scheduler (sequential), director (rule-based)
   governance: approvals, budget (+reservations), audit, policy
   memory: scopes + verification + FTS5
   production: deliverables, quality gates, release preparation, recovery
   integrations: unity (registry, assets, csharp, runner), git (read-only), steam (stub, no access)
   studio: projects (profile/milestones/modes), insights (dashboard aggregations), reports
                    SQLite (migrations 001-017)
```

## Control flow for restricted work
Dashboard/CLI/agent call -> service verifies the `Principal` (signed, current) -> permission via `require_human` -> policy rule
(`PolicyManager.enforce` where wired) -> approval consumption where gated -> transaction -> audit entry. Agents and system
principals never hold operator permissions; the Director and scheduler act as `system:*` principals that can file requests and
run bounded local work but cannot approve, review, verify, release or change governance.

## Project isolation
Every Phase 6-8 table carries `project_id`; services reject cross-project references (task, build run, asset file, release
attachment) and queries filter by project. Memory retrieval stays scoped (studio shared, project/agent private). Tested in
`test_production_phase8.py::test_multi_project_isolation_across_every_production_surface` and the Phase 7 asset tests. Residual:
operators are studio-wide (no per-project membership/ACL), so any operator can act on any project.

## Failure handling
Transactions roll back on error; migrations are transactional (FK-off mode for rebuilds); restart recovery frees stuck agents and
re-syncs workflows; recovery service records failures, bounds retries and refuses unsafe repeats; Unity runner enforces timeouts and
evidence checks; the scheduler records failed decisions and re-raises unexpected exceptions.

## Known architectural limits
In-process trust boundary (same process can reach the signing key); SQLite single writer and no encryption; no scheduler daemon;
per-project membership exists but legacy projects stay 'open'; regex-level C# inspection; the policy engine is wired for Unity execution and release preparation (and
some Phase 4 rules); execution-mode checks in the scheduler and most other checks are still service-local
(see the enforcement inventory in `GOVERNANCE.md`).
