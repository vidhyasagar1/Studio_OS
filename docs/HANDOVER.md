# Handover

The current, detailed handover is **`NEXT_SESSION_HANDOVER.md`**. Status of every phase: `PHASE_STATUS.md`.

## State
Phases 2-8 are implemented on `develop`, **uncommitted**. Full suite: 674 passed, 10 skipped (8 opt-in browser tests + 2 symlink); browser suite 8 passed (symlink privilege), 0 failed.
Schema 12. Coverage is not measured. See `PROJECT_STATUS.md` and `SECURITY.md`.

## Resume in 10 minutes
1. `scripts\setup.bat` (idempotent). The dev DB migrates to schema 12 automatically.
2. Create the first owner if none exists: `set PYTHONPATH=src` then
   `.venv\Scripts\python.exe -m studioos.studio.main operator-add YourName` (hidden passphrase prompt, 12+ chars).
3. `scripts\health_check.bat` -> `scripts\run_dashboard.bat` -> sign in from the sidebar.
4. `scripts\run_tests.bat` (about 3 minutes; scrypt and Streamlit tests are slow by design).
5. Read `CLAUDE.md` (the rules) and `docs/SECURITY.md` (what is and is not enforced).

## Where things are
- Identity/authorization: `core/identity.py` (`require_human(principal, Permission.X)`; role matrix `ROLE_PERMISSIONS`).
- Gates: `tasks/task_manager.py`, `agents/execution_adapter.py`; triggers in migrations 006 and 009.
- Money: `governance/budget_manager.py`; approvals: `approval_manager.py`; policy: `policy_manager.py`; memory: `memory/memory_manager.py`.
- Agents: `agents/{registry,lifecycle,runtime,messaging}.py`. Orchestration: `studio/{scheduler,director,orchestrator}.py`.
- Paths: `core/fs_policy.py`; Git: `integrations/git/__init__.py`; timeouts: `providers/deterministic.py`.
- Tests that prove the controls: `tests/security/`.

## Gotchas
- New migration = new numbered file; never edit applied ones (001-018). Table rebuild needs the FK-off header.
- New `STUDIOOS_*` variable => add to `.env.example`; new table => add to `ARCHITECTURE.md` (tests check both).
- `tests/conftest.py::make_people` creates owner/approver/operator/viewer principals.
- On Windows use `;` between `PYTHONPATH` entries. Do not rename `dashboard/views` to `pages`.

## Failing tests
None. One skipped test needs symlink privilege (Developer Mode or elevated shell).

## Phase 9 notes
**What changed:** central project-action policy (`PROJECT_ACTIONS`), `None` = anonymous and infrastructure views, project-isolated
workflows/memory/approvals/reports, audit hash chain + correlation ids + session registry (013), money guards (014), provider project
grants (015), audit indexes (016), three new dashboard pages, controlled open -> members transition, real-Unity probe validation.
**Breaking changes:** principal-less reads of members-only projects are refused (use a principal or `for_component(...)`); human-name
strings are refused as approval requesters; `lifecycle.transition` has no `trusted` argument; a studio owner needs project-admin
membership to change gates / execution mode / provider grants; nobody can change their own role or deactivate themself.
**Start:** see `OPERATIONAL_RUNBOOK.md`. Back up before upgrading (migrations 013-016).
**Remaining:** see `PHASE_9_IMPLEMENTATION_REPORT.md` sections 18-19 (Phase 10 recommendations).
