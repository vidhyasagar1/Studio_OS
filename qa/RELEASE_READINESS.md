# StudioOS release readiness (QA pass 2)

Verdict: **READY WITH LIMITATIONS** (for the areas tested). Not a production-readiness claim for the whole product.

## What was verified (actual results)
- Full suite with the real-browser tests enabled, run twice during this pass; the final run's failures were investigated and fixed
  (2 caused by my own changes: an over-broad wording edit and a variable name flagged by the secret scan; 1 order-dependent test; 1 sanity guard).
- 14 dashboard pages x 4 screen sizes (1920x1080, 1366x768, 768x1024, 390x844) x 2 roles: no exceptions, no horizontal overflow.
- Every enabled button on every page clicked: no page crashes. Every tab on every page opened.
- Read-only users (viewer, signed-out) clicked every mutating control: database snapshot unchanged.
- Journeys with database verification: task create/submit, project create/validate/add member, approvals (requester refused, approver decides),
  workflow initialize/start/cancel, budget (spend without approval refused), hostile search input, agent pause/resume, operator creation and sign-in.
- Concurrency: single-use approval, parallel task/project creation, concurrent submit.

## Defects found and fixed: 12 (see BUG_REPORT.md), each with a regression test
Highest severity: B9 concurrent task moves (fixed), B1/B2 selection reset and invisible notices (fixed).

## Outstanding limitations
1. Scheduler/Director, Production/Unity, Memory writes, Budget set/reserve with a valid approval and workflow stage outcomes were not driven end to end in the browser.
2. Memory concurrency: fixed and tested (B10). Budget ledger and workflow engine concurrency: tested, two defects fixed (B11, B12). Provider activations, scheduler/director and audit-chain appends were not tested concurrently.
3. No full role x operation matrix through the UI; backend authorization relies on the existing security suite.
4. Database restore, backup scheduling and real Unity/external providers were not exercised (by design).
5. Responsive checks detect overflow and exceptions, not visual quality; screenshots in qa/evidence/ (not committed) were only spot-checked by eye.
6. The dashboard has no automatic code reload in this setup: restart (scripts\stop.bat, scripts\start.bat) after updating.

## Final full-suite result
1090 passed, 6 skipped, 1 failed: `tests/browser/test_browser.py::test_project_isolation_in_the_browser` (pre-existing test, flaky by its own commit
history `5c540dc`; the page stayed on Overview after sidebar navigation). It passed 3/3 when rerun alone. Treated as a known flake, not a regression;
it is unrelated to the files changed in this pass.
