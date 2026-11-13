# StudioOS release readiness (QA pass 5)

## Decision: READY AS A LOCAL, SINGLE-MACHINE STUDIO TOOL (release candidate). NOT approved for production, remote or multi-user deployment.
No known critical or high-severity defect is open. The decision is withheld from "production release" for the reasons under "Release blockers":
two integrations are only partly verified, the security audit is thorough but not provably exhaustive, and there is no TLS or remote hardening.

## Verified (actual results)
- Full suite with real-browser tests and real Unity: **1273 passed, 5 skipped, 0 failed** (`TEST_EXECUTION_REPORT.md`, `logs/full_run_pass5c.txt`).
- **Authentication and isolation.** Nothing renders for an unauthenticated visitor on any of 15 URLs (fresh-profile browser tests); sign-out, refresh,
  server-side revocation, a server restart and a real 5-minute expiry all end the session. Every dashboard project read is authorised in the backend
  (`ScopedReads`, `StudioInsights`, `TaskManager`), and an allowlist test fails the build if a view calls any unreviewed service method.
- **Defects found and fixed in this campaign (each has regression tests):** S1 task Board leak to signed-out visitors; S2 audit trail; S3-S6 production,
  budget, workflow, agent-history, memory-queue, provider and membership reads; **S7 a deliverable's author could approve their own deliverable**;
  B14 tab reset after an action; B15 selected item jumping after a status change; I1 orphaned test browsers/servers.
- **Access policy.** New projects are members-only. Legacy open projects are never migrated silently (tested across restarts); migration is explicit,
  owner-only, confirmed, all-or-nothing, audited and reversible.
- **Browser journeys with database checks:** sign-in/out/expiry/revocation/restart; projects and members; tasks (create, submit, assign, dependency, cancel,
  invalid transition, selection stays); Kanban at 4 screen sizes; approvals; workflow (init, start, cancel, checkpoint, stage outcome with permission
  refusals); Scheduler (exactly one task, stops at review) and Director (preview creates nothing); memory (create, verify, edit, supersede, permissions);
  budget (set, reserve against a scoped approval, duplicate/missing/over-limit refusals, release); deliverables (review by a separate human, author
  refused); release plans (nothing publishes); quality gates; Unity registration with path-policy refusals; backup creation; viewers clicked through every page.
- **Reliability:** concurrency (tasks, memory, budget, workflow); kill-mid-transaction recovery; interrupted restore; backup/restore; migrations; provider failure.
- **Real Unity 2022.3.28f1:** 17 of 17 steps passed (EditMode 13/13, PlayMode 7/7, Windows build, smoke run, injected syntax/missing-type/failing-test cases classified and recovered).
- **Clean setup:** init, health, first owner and a restart in a brand-new directory through the real CLI (regression test); the Windows scripts are tested in a fresh copy.

## Release blockers (for production use; none blocks local use)
1. **Live AI providers were never run** (paid; keys and authorization needed). Only fail-closed behaviour and local stubs are verified. Provider tests stay opt-in.
2. **No TLS or remote hardening.** The dashboard is for localhost; sessions are per browser session.
3. **The access audit is not provably exhaustive.** Every dashboard read path and the data types tested are covered, but the service API still has its
   documented anonymous mode for legacy open projects, trusted internal components read across projects by design, and scripts calling services directly
   are outside the dashboard guarantee.
4. A decision is needed on moving any remaining legacy open project to members-only (Security and Access; nothing is migrated automatically).

## Known limitations
- Tasks have no edit-after-creation UI for title/description (not a supported action); priority and due date are set at creation.
- Not clicked in the browser: autonomous scheduler tick, memory conflict resolution, category limits and non-money usage, backup restore (intentionally never an overwrite).
- Stage completion in the workflow-outcome journey is arranged by a test-only SQL update on the disposable database; stage execution by agents is covered by service tests.
- Agents are definitions run by a deterministic provider inside the governed, bounded, human-gated framework; there is no further autonomous AI execution. Git commit/push is not a product feature.
- Coverage percentage is not measured (no coverage tool installed; installs are not permitted).
- Responsive checks: every page for horizontal overflow at 1920/1366/768/390, the Task board for layout; no per-page visual design review.

## Needs your authorization or external access
Provider API keys and permission to spend for the live provider tests; the decision on legacy open projects; any TLS/remote deployment plan.
