# Developer guide

For the working agreement and the security rules that must not be weakened, read `CLAUDE.md` first. This page is the practical map.

## Setup and daily commands (Windows, Python 3.13)
```bat
scripts\setup.bat                  :: .venv only if missing; installs only what is missing
set PYTHONPATH=src;.
.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider                       :: default suite (headless; about 15 minutes)
set STUDIOOS_BROWSER_TESTS=1 && .venv\Scripts\python.exe -m pytest -q           :: plus the real-browser tests (about 30 minutes)
scripts\health_check.bat           :: exit 0 = healthy
scripts\run_dashboard.bat          :: http://localhost:8501
```
Never import `studioos.dashboard.app` from a script (it initialises the default database). Ad-hoc scripts need `PYTHONPATH=src`.

## Architecture in one paragraph
A modular monolith. `core/` (config, SQLite with `transaction()`, migrations, identity, permissions) -> domain services (`tasks/`,
`workflows/`, `governance/`, `memory/`, `production/`, `integrations/`) -> `studio/` (orchestrator wiring everything, scheduler, director,
insights, scoped reads, reports) -> `dashboard/` (Streamlit; `views/` are thin: they render what the services return and hold no business
rules). Schema changes are new numbered files in `database/migrations/`; never edit an applied one.

## How data reaches a page (the rule that prevents cross-project leaks)
1. **No page renders for an unauthenticated visitor.** `dashboard/app.py` stops after the sign-in form. Do not add a page that renders earlier.
2. **A view never calls a raw service for project data.** Project-scoped reads go through one of:
   - `o.tasks.list_tasks(..., principal=...)` / `get_task(id, principal)` (tasks, authorised in `TaskManager._authorize`);
   - `o.insights.*(principal, ...)` (board, next actions, workforce, approvals, audit events, project agents; each filters by
     `visible_project_ids(principal)`);
   - `o.reads(principal)` / `components.ui.reads(o)` = `studio/scoped_reads.py` (budget, workflows, scheduler decisions, executions,
     deliverables, releases, quality gates, Unity records, recovery, milestones, members, agent execution history, memory review queue).
     It raises `PermissionDenied` (audited) for a project the caller cannot view.
3. **Adding a read?** Add a method to `ScopedReads` (or a principal-taking method on `StudioInsights`), call it from the view, and extend
   `tests/security/test_scoped_reads.py`. Two source-scan tests fail the build if a view calls a raw service for a read, or runs SQL itself.
4. Rendering untrusted text: `md_escape` or `st.text`. `unsafe_allow_html` only for the static CSS constant.
5. Writes go through services that authorise and audit; the view only calls `run_action(lambda: service.method(..., actor), "Done")`.

## Dashboard conventions that exist because of past bugs
- Use `select_obj()` for selectboxes of objects (selects by id; a plain selectbox resets when the object changes).
- After a successful action call `st.rerun()`; `run_action` stores the message in `session_state["_flash"]` and `page_header` shows it
  in an always-present `st.empty()` slot. Do not insert/remove elements above `st.tabs`, or Streamlit resets the selected tab (B14).
- Tables: `table(rows, empty_text)`; Streamlit draws them on a canvas, so tests assert through the database or selectors, not table text.
- Do not rename `dashboard/views` back to `pages`.

## Tests
`tests/unit`, `tests/integration`, `tests/security` (authorisation, isolation, concurrency, crash recovery), `tests/acceptance`,
`tests/browser` (real Chrome/Edge through `tests/browser/cdp.py`, opt-in), `tests/live` (opt-in: real providers, real Unity).
- Fixtures: `orch` (a fresh orchestrator on a temporary database), `orch.people` (owner, operator, approver, viewer principals).
- AppTest pages: `tests/integration/test_dashboard.py::make(tmp_path, page, actor=..., seed=...)`.
- Browser tests use a fresh browser profile per test and a disposable "QA studio" database (`qa_app`); they never touch `data/studioos.db`.
  If a stale browser or server holds a port, set `STUDIOOS_TEST_APP_PORT` / `STUDIOOS_TEST_CDP_PORT`.
- Every defect gets a regression test; never weaken an assertion to get green.
- A secret-scan test rejects `password|secret|token = "..."` patterns in the repository.

## Release checklist (local)
Full suite with `STUDIOOS_BROWSER_TESTS=1`; `scripts\health_check.bat`; update `docs/SECURITY.md`, `docs/PROJECT_STATUS.md`,
`docs/HANDOVER.md` and the `qa/` reports when behaviour or limits change; commit only intentionally changed files.
