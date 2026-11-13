# Security report: unauthenticated task visibility (S1)

## Summary
A signed-out visitor, a signed-in user who was not a member of a project, and every other role could read **task titles, assignments and
approval subjects of members-only projects** through several dashboard pages. The task Board was the most visible case.
Reproduced in a real browser against the live dashboard (fresh profile, no sign-in): the two tasks of the real, members-only project
were shown under the "assigned" column while the page said "No projects are visible to you" and every metric read 0.

## Exact cause
The affected pages read through trusted, membership-blind services and rendered the result without checking the viewer:

| Page | Read path | Leaked |
|---|---|---|
| Tasks (Board view) | `StudioInsights.task_board()` -> `tasks.for_component("insights")` (trusted view, no principal) | titles of all tasks in board statuses |
| Studio Overview ("Next actions") | `scheduler.next_actions()` (trusted view) | titles, status, priority, agent, due date |
| Scheduler and Director ("Next actions across the studio") | same | same |
| Agents, Reports and Settings (Agents tab) | `StudioInsights.workforce()` | "current task" title, open-task counts and execution history across all projects |
| Governance and Approvals | `approvals.pending()` / `approvals.list()` | subject, details, evidence of every approval, **to signed-out visitors too** |
| Projects (team table) | `StudioInsights.project_agents(project_id)` | agent workload of a project the caller could not open |
| (any page) | `seed_demo()` created the demo project as legacy `open`, readable by anonymous visitors | all demo tasks |

Why the List view did not leak: it was already filtered with `visible_projects()`. The Board, the metrics and these other pages each
bypassed it, so the same page showed different data in two views (and the metric tiles read 0 while the Board showed tasks).

## Was private data exposed?
Yes, in the sense above: titles/assignments/approval subjects of members-only projects to anyone who could open the dashboard URL.
On the real database that was the 2 assigned tasks of "The Ashen Crown" (titles of planned design tasks). No task descriptions, memory
text, budget figures or credentials were found in any rendered page during the audit. I cannot say whether anyone other than the
operator opened the dashboard while it was exposed (it listens on localhost only, per the docs).

## Fixes
1. **Service layer** (`studio/insights.py`): every dashboard-facing read model now takes the caller's principal (required argument)
   and filters by project visibility: `task_board`, `next_actions`, `workforce`, `project_agents`, `approvals`, `pending_approvals`,
   plus a shared `visible_project_ids`. Approvals are never listed to a signed-out caller.
2. **One data source on the Task page**: the Board is built from the same filtered list as the table and the metric tiles.
3. **Demo data** is created members-only and owned by the operator who loads it (`orchestrator.seed_demo`).
4. **Authentication gate** (`dashboard/app.py`): no page, navigation entry or data is rendered for an unauthenticated visitor on any URL.
   Only the sign-in form and one line of text are shown.

## Tests (all new, all failing before the fix where applicable)
| Test | Covers |
|---|---|
| `tests/security/test_anonymous_exposure.py` (46 cases) | every page x {anonymous, viewer non-member, approver non-member}, scanning for markers planted in tasks (draft/pending/assigned/in-progress), memory, approvals, budget, milestones, descriptions; includes a positive control. **10 failed before the fix, all pass after.** |
| `tests/security/test_insights_visibility.py` (9) | each read model's authorization directly, demo data privacy, revoked/expired session, forged principal |
| `tests/integration/test_task_board_consistency.py` (8) | metrics add up, board = list under every filter, signed-out and revoked-session boards are empty |
| `tests/browser/test_auth_and_board_browser.py` (25, real Chrome/Edge, fresh profile each) | 15 direct URLs show only the gate, Board unreachable, sign-out, refresh and new-browser end the session, wrong credentials, cross-project (Alice/Vera cannot see Eclipse on 5 pages), Kanban layout at 4 screen sizes, metric/board/list consistency |

## Remaining limitations (not fixed, stated plainly)
1. **Service API still has an anonymous mode.** `TaskManager.list_tasks(principal=None)` and similar calls return data of legacy
   `open` projects by design (documented rule 10i). The dashboard can no longer reach that path, but a script or future page calling the
   service directly with `None` would. Existing databases may still contain legacy open projects: move them to members-only
   (Security and Access -> "Legacy open projects").
2. **The audit covered the data planted for it** (tasks, memory, approvals, budget notes, milestones, project names/descriptions).
   Modules not seeded in the audit (deliverables, Unity records, release plans, quality reports, audit-event details) were not
   scanned for cross-project leakage. They render only for projects picked from the visibility-filtered selector, but that is not proven here.
3. Sessions live in the Streamlit session: a refresh or new browser needs a new sign-in; sign-out revokes the session server-side.
   There is no TLS or remote-access hardening (the dashboard is localhost-only).
4. Trusted internal components still read across projects by design (scheduler, policy, reports); the fix constrains what the
   dashboard shows, not what those components can read.

## Pass 4 addendum: audit events and production-area reads
- **S2 (high):** the Approvals "Audit trail" listed every project's approval events to any signed-in user, and `project.created` entries (no
  `project_id`, project name in details) passed the Overview audit filter. Fixed by `StudioInsights.audit_events` (project resolved from
  `project_id` or the entity; signed-out gets nothing). Confirmed leaking before the fix. Tests: `tests/security/test_audit_visibility.py`.
- **S3 (high, defence in depth):** deliverable, release-plan, quality-gate, Unity and recovery reads had no backend authorization. Fixed by
  `orchestrator.reads(principal)` (`studio/scoped_reads.py`); a source-scan test forbids raw reads in dashboard views.
  Tests: `tests/security/test_scoped_reads.py` (non-member, signed-out, forged, revoked, audited denial, legacy open project).
- Full run after these changes (browser tests on): **1211 passed, 6 skipped, 0 failed** (log: `logs/full_run_pass4.txt`, not committed).
  Skips: 3 opt-in live-provider tests, 1 real-Unity test, 2 symlink-privilege tests (`test_filesystem.py:110`, `test_verification_unity.py:326`).
- Still unverified: file paths/metadata in other modules, workflow/agent records beyond the planted markers, a browser-driven check of
  Production-page reads, and every remaining module in the mission list.

## Pass 4 addendum 2: remaining read paths (S4, S5)
- **S4:** budget, workflow, scheduler-decision, execution, milestone, membership and project-health reads (and the Security page's membership
  history) are routed through `ScopedReads`; run and task ids resolve to their project before anything is read. `budget.rejections` and
  `workflows.list_runs` without a project id would list every project, so the scoped versions require one.
- **S5:** the Agents "Execution history" ran raw SQL (every project's executions were visible to any signed-in user); Memory "due for review"
  with studio scope returned entries of every project. Both fixed and tested.
- Evidence: `tests/security/test_scoped_reads.py` (19 cases: member, every project role, removed member, non-member, signed-out) plus source-scan
  tests that fail if a dashboard view makes a raw project read or runs SQL itself; the exposure audit is now 49 cases incl. deliverable and
  checkpoint markers.
- **Still open or by design:** the service API anonymous mode for legacy open projects (an explicit migration path exists); trusted internal
  components read across projects; studio admins see studio-wide security events by design; no TLS (localhost only); the Streamlit WebSocket
  transport was not attacked independently; scripts that call services directly are outside the dashboard guarantee.

## Pass 5 addendum 3: S6, S7 and the project access policy
- **S7 (high):** the author or submitter of a deliverable could approve it themselves. Fixed with the approvals' separation-of-duties rule (refused while
  another eligible reviewer exists; a one-person studio is allowed and audited as self-reviewed). `tests/security/test_deliverable_separation_of_duties.py`.
- **S6:** provider readiness/activation, the membership transition report and the global pending-approvals list were raw reads in views; now scoped.
  `tests/security/test_scoped_reads.py::test_dashboard_views_call_only_reviewed_service_methods` fails the build if a view calls any service method that
  has not been reviewed for authorization, so a new raw read cannot slip in silently.
- **Access policy** (`docs/SECURITY.md` 6g, `tests/security/test_legacy_project_policy.py`): new projects are members-only; legacy open projects are never
  migrated silently; migration is owner-only, confirmed, all-or-nothing, audited, reversible; anonymous callers never read private data.
- **Still not claimed:** that no other path exists. Open items: the service API's anonymous mode for legacy open projects (by design), trusted internal
  components, scripts calling services directly, no TLS (localhost only), the Streamlit transport itself not attacked independently.
