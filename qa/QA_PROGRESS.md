# QA progress

Disposable QA studio ("StudioOS QA Test Studio": MAHARAJ, Eclipse, Nova; owner / operator / approver / viewer identities; seeded tasks incl. cancelled and gated,
two pending approvals) is created by `tests/browser/test_qa_studio_browser.py` on a temporary database. The real `data/studioos.db` is never touched.
Screenshots (desktop + mobile, every page, two roles) are written to `qa/evidence/` (not committed).

## Pages completed (real browser: Chrome/Edge over CDP)
| Page | Renders at 1920/1366/768/390 | All buttons clicked | CRUD / persistence checked | Roles | Result |
|------|------|------|------|------|------|
| Task Management | yes | yes | create, submit, edit/cancel/deps (backend) | operator | fixed B1-B5, B9 |
| Projects | yes | yes | create (empty, 300 chars, valid), add member; DB checked | operator, viewer | fixed B6 |
| Approvals | yes | yes | request validation, decide; DB checked | operator refused, approver ok | pass |
| Workflows | yes | yes | initialize, start, cancel; DB checked | operator | pass |
| Budget | yes | yes | actual spend without approval refused, no row written | operator | pass |
| Memory | yes | yes | hostile search input (SQL/HTML/long); data intact | operator | pass |
| Agents | yes | yes | pause/resume; DB + page refresh | operator | fixed B7 |
| Governance Overview | yes | yes | read-only page | operator, viewer | pass |
| Security and Access (users/roles) | yes | yes | create operator: empty/short/valid; secret never echoed or stored; new operator signs in | owner, viewer | pass |
| System Health | yes | yes (every tab) | read-only | owner, viewer | fixed B8 |
| Reports and Settings | yes | yes (every tab) | read-only tabs | owner | fixed B8 |
| Overview, Scheduler/Director, Production and Unity | yes | yes | NOT exercised beyond render + click-everything | operator | partial |

## Cross-cutting
- Read-only users (viewer, signed-out) clicked every mutating control on every page: a database snapshot (11 counters) was unchanged. Pass.
- Concurrency: tasks (B9), memory (B10), budget ledger (B11) and workflow engine (B12): 24 tests, 4 defect groups found and fixed.

## Not done (honest gaps)
- Scheduler/Director, Production/Unity and Memory create/verify, Budget set/reserve with a valid approval, Workflow stage outcomes were only render + click-all tested, not exercised end to end in the browser.
- No full role x operation matrix through the UI (only viewer/signed-out "cannot change anything" and operator/approver on approvals).
- Database restore was not tested. Memory concurrency is covered (B10).
- No test against a real Unity project or external provider (by design).

## Pass 3: security investigation (S1) and Kanban redesign
Status: fixes implemented and verified, NOT committed (awaiting founder review of qa/SECURITY_REPORT.md).
- Phase 1 authentication/security: fresh-browser audit of 15 URLs; cause, fixes and tests in `qa/SECURITY_REPORT.md`.
- Phase 2/3 Task Management and Kanban: one filtered data source for table, board and metrics; 280px scrolling columns; verified at 1920/1366/768/390.
- Tests: audit 10 failed -> 46 pass; +9 visibility, +8 board consistency, +25 real-browser tests. Full suite (browser on): 1198 passed, 6 skipped, 0 failed.
- Evidence: qa/evidence/AFTER_board_{desktop,laptop,tablet,mobile}.png, AFTER_anonymous_tasks_gate.png (untracked, never commit).
- Not yet done (phase 4 of the resume prompt): browser QA of Scheduler/Director, Production/Unity writes, Memory writes, budget set/reserve, workflow outcomes. Resume there after the founder approves the commit.

## Pass 4 (autonomous completion mission) - phase 1: remaining security audit
Done: audit-event filtering (S2), backend-enforced production-area reads (S3), 12 new tests, full suite 1211 passed / 6 skipped / 0 failed.
Next: browser coverage for Scheduler, Production writes, Memory, Budget, Workflow; remaining audit data types; docs; release scripts.

## Pass 4 summary (phases A-F)
- A: 10 new real-browser journeys (Memory, Budget, Workflow, Scheduler/Director, Production): all pass; found B14.
- B: S4 and S5 found and fixed (backend-enforced reads for budget, workflows, scheduler, executions, project records, agent history, memory queue).
- D: crash-recovery tests added; existing backup/restore, migration, provider-failure and concurrency coverage re-verified in the full run.
- E: DEVELOPER_GUIDE.md and TROUBLESHOOTING.md added; README and USER_GUIDE corrected (the signed-out dashboard shows nothing).
- F: full suite 1234 passed / 6 skipped / 0 failed. See TEST_EXECUTION_REPORT.md and RELEASE_READINESS.md for the limits.

## Pass 5 summary (autonomous completion, continued)
- Infrastructure: stale debug-port holders inspected (only my own processes stopped); browser/server processes are tracked and killed as trees,
  a per-test watchdog and session finalizer added, ports configurable; 4 tests prove it. Zero orphans after a full run.
- Journeys added (real browser + database): task lifecycle, memory trust/edit/supersede, budget reservation with approvals, scheduler run, workflow
  stage outcome with permission refusals, quality gate, Unity registration with path policy, backup, session revocation, real 5-minute expiry, server restart.
- Security: S6 (remaining raw reads) and **S7 (author could approve own deliverable)** fixed; allowlist test for every service call a view makes;
  legacy-project policy tests (11).
- UX: B15 (selection jumped after a status change) fixed centrally in `select_id`/`select_obj`.
- Unity: the opt-in real validation was run (Unity 2022.3.28f1 is installed): 17/17 steps. Earlier reports that implied no editor were wrong and are corrected.
- Final: 1273 passed, 5 skipped, 0 failed (`TEST_EXECUTION_REPORT.md`). Decision and blockers: `RELEASE_READINESS.md`.
