# StudioOS release readiness (QA pass 3, after finding S1)

## Verdict: NOT YET RELEASE-READY. Needs your review of `SECURITY_REPORT.md`, then a clean final run.
Reasons: this QA pass previously reported "ready with limitations" while a **critical authorization bypass (S1)** was present: members-only
task titles and approval subjects were visible to signed-out visitors. That verdict was wrong. S1 and the unusable Kanban board are now fixed
and tested, but the audit that found S1 only covered the data it planted, and an anonymous mode still exists at the service API
(see "Remaining vulnerabilities"). I am not marking the product release-ready until you have reviewed those.

## What is fixed and proven (actual results)
- S1: 10 audit cases failed before the fix; all 46 pass after (every page x anonymous / non-member viewer / non-member approver).
- Real browser, fresh profile each test: all 15 direct URLs show only the sign-in gate; the Board cannot be reached signed out; sign-out,
  refresh and a new browser all end the session; wrong credentials never open one; Alice/Vera cannot see Eclipse tasks on 5 pages.
- Kanban: columns >= 260px, title width >= 150px, board scrolls inside its own container, no page overflow at 1920/1366/768/390; board columns,
  cards and metric tiles all equal "Tasks shown"; filters apply identically to list, board and metrics.
- Concurrency (tasks, memory, budget, workflow): 24 tests, 4 defect groups fixed earlier (B9-B12).
- Last full run (browser enabled) before the fixes in this section's tests were adjusted: see `SECURITY_REPORT.md` and the report in chat for the final number.

## Remaining vulnerabilities and limitations
1. Service API anonymous mode (`principal=None` reads legacy `open` projects) still exists by documented design; the dashboard no longer reaches it.
   Legacy open projects in existing databases remain readable by direct service callers until moved to members-only.
2. The exposure audit scanned tasks, memory, approvals, budget notes, milestones and project names/descriptions. Deliverables, Unity records,
   release plans, quality reports and audit-event details were not scanned for cross-project leakage.
3. Trusted internal components (scheduler, policy, reports) still read across projects by design.
4. No TLS or remote hardening (localhost only); sessions are per Streamlit session with an 8h TTL.
5. Not driven end to end in the browser: Scheduler/Director, Production/Unity writes, Memory writes, budget set/reserve with a valid approval,
   workflow stage outcomes. Database restore not tested. Provider activations, scheduler/director and audit-chain appends not tested concurrently.
6. One pre-existing flaky browser test (`test_project_isolation_in_the_browser`) failed once under load in an earlier full run and passed alone.
