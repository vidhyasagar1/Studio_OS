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
- Concurrency: single-use approval consumed once under 8 threads; parallel task/project creation; concurrent submit (found and fixed B9).

## Not done (honest gaps)
- Scheduler/Director, Production/Unity and Memory create/verify, Budget set/reserve with a valid approval, Workflow stage outcomes were only render + click-all tested, not exercised end to end in the browser.
- No full role x operation matrix through the UI (only viewer/signed-out "cannot change anything" and operator/approver on approvals).
- Memory manager concurrency (see BUG_REPORT observations) and database restore were not tested.
- No test against a real Unity project or external provider (by design).
