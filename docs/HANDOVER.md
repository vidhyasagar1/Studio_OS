# Handover

## State
Phase 1.1 (governance hardening) is implemented and tested on `develop`, **uncommitted**. Full suite: 336 passed,
1 skipped (symlink privilege), 0 failed. Coverage is not measured. See `PROJECT_STATUS.md` and `SECURITY.md`.

## Resume in 10 minutes
1. `scripts\setup.bat` (idempotent). The dev DB migrates to schema 6 automatically.
2. Create the first owner: `set PYTHONPATH=src` then
   `.venv\Scripts\python.exe -m studioos.studio.main operator-add YourName` (hidden passphrase prompt, 12+ chars).
3. `scripts\health_check.bat` -> `scripts\run_dashboard.bat` -> sign in from the sidebar.
4. `scripts\run_tests.bat` (about 2 minutes; scrypt and Streamlit tests are slow by design).
5. Read `CLAUDE.md` (the rules) and `docs/SECURITY.md` (what is and is not enforced).

## Where things are
- Identity/authorization: `src/studioos/core/identity.py`. Every governed service takes a `Principal` and calls
  `identity.require_human(principal, Permission.X)`. Role matrix: `ROLE_PERMISSIONS`.
- Gates: `tasks/task_manager.py` (`transition`, `set_approval_requirement`), `agents/execution_adapter.py` (`_enforce_gate`),
  triggers in `database/migrations/006_hardening.sql`.
- Money: `governance/budget_manager.py`; approvals: `governance/approval_manager.py`; memory: `memory/memory_manager.py`.
- Paths: `core/fs_policy.py` (roots from `STUDIOOS_*_ROOTS`); Git: `integrations/git/__init__.py`.
- Timeouts: `providers/deterministic.py` (`register_isolated_handler` for enforceable termination).
- Dashboard: `dashboard/app.py` (sign-in), `dashboard/components/ui.py` (`md_escape`, `plain`, `need_actor`), `dashboard/views/*`.
- Tests that prove the fixes: `tests/security/` (one file per audit finding).

## Gotchas
- A new DB trigger or migration = new numbered file; never edit `001..006`. Update `ARCHITECTURE.md` table list (a test checks it).
- `STUDIOOS_*` env var added in code => add it to `.env.example` (a test checks it).
- Test helper `tests/conftest.py::make_people` creates owner/approver/operator/viewer principals; `orch` fixture uses it.
- Dashboard tests build the orchestrator once per DB (`st.cache_resource`) so signed-in principals survive reruns.
- On Windows use `;` between several `PYTHONPATH` entries (Git Bash `:` breaks).
- Do not rename `dashboard/views` to `pages`.

## Before first commit (suggested, not done)
Review `git status`; delete the leftover prototype folders (PROJECT_STATUS #11); split commits (core+identity+migrations,
governance/memory, dashboard, tests/docs); enable GitHub branch protection on `main`.

## Failing tests
None. One skipped test needs symlink privilege (Developer Mode or elevated shell) to run.
