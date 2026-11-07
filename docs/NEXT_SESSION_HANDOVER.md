# Next session handover (updated after every work package)

Branch `develop`, remote `origin` (https://github.com/vidhyasagar1/Studio_OS.git). Authorized: normal commits and pushes to `develop`
after verification. Never: force push, destructive git, `main`, secrets, paid/external calls, deleting user data or projects.

## Completed and pushed (see `FINAL_IMPLEMENTATION_REPORT.md` for evidence)
WP1-WP7: audit, central authorization, audit integrity, legacy project transition, integer money (schema 18), encrypted backups
(DPAPI), real AI provider clients with bounded activation (schema 19; mock-tested only).
WP8: real Unity validation on a disposable game (this commit).

## Remaining, in order
WP9 Studio Director and workflow completion - WP10 dashboard completion (17 areas, role matrix tests) - WP11 Windows installation and
operations (start/stop/backup/restore scripts, isolated fresh-setup test) - WP12 performance and reliability - WP13 full test campaign -
WP14 documentation set - WP15 final regression, push, verification, final report.

## How to resume
1. `git fetch origin && git status` (expect clean and in sync with `origin/develop`).
2. Read `docs/FINAL_IMPLEMENTATION_REPORT.md` section 1 (status table) and continue with the first work package not marked implemented.
3. Full suite: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="src;." .venv\Scripts\python.exe -m pytest -q -p no:cacheprovider -rs` (about 10 min);
   browser suite: set `STUDIOOS_BROWSER_TESTS=1` and run `tests/browser`. Never import `studioos.dashboard.app` in a script.
4. Real-Unity validation (3 min, opt-in): `.venv\Scripts\python.exe -m tests.live.unity_real_game --workdir <new empty scratch folder>`.
