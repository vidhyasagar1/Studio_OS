# StudioOS QA - Bug Report

Status: this QA pass was scoped to the Task Management journey plus dashboard-wide patterns found while testing it.
Not every page was exercised by hand (see QA_PROGRESS.md for what was and was not covered).

| ID | Severity | Defect | Root cause | Fix | Regression test |
|----|----------|--------|------------|-----|-----------------|
| B1 | High | Task page actions (e.g. "Submit") appeared to vanish / jump to another task after an action | `st.selectbox` was given Task objects; after a status change the old option no longer compared equal, so Streamlit reset the selection to the first task | new `select_obj()` helper selects by id; applied to ~20 selectboxes across pages | `tests/integration/test_task_submit_flow.py`, `tests/browser/test_task_flow_browser.py` |
| B2 | High | Success notices ("Task created", "Submitted") never visible | `run_action` showed the message and the caller immediately called `st.rerun()`, wiping it | `run_action` stores a short-lived flash message shown by `page_header` after the rerun | `tests/browser/test_task_flow_browser.py::test_create_then_submit_a_task_in_the_real_browser` |
| B3 | Medium | "Create task" silently did nothing under "All projects" or when signed out | form required a specific project and gave no feedback | form has its own Project dropdown; warning when signed out/no project | `tests/integration/test_task_submit_flow.py` |
| B4 | Medium | "Submit" button hidden for non-draft tasks, with no explanation | button only rendered for drafts | always shown, disabled with a reason; status shown in the Task dropdown; "next step" hint | browser test (disabled state asserted) |
| B5 | Medium | Invalid priority / status raised bare `ValueError` instead of `ValidationFailed` (would crash dashboard `run_action`, which only catches `StudioOSError`) | direct `TaskPriority(x)` / `TaskStatus(x)` conversion | `_enum()` helper in `task_manager.py` | `tests/unit/test_task_edge_cases.py` |
| B6 | Medium | A project could be created with a 300-character name (task titles are capped at 200) | no length validation in `TaskManager.create_project` | name <= 200 chars, description <= 20,000 | `tests/unit/test_task_edge_cases.py::test_project_name_and_description_have_length_limits`, `test_projects_create_validate_persist` (browser) |
| B7 | Medium | Agents page: after Pause/Resume the table kept the old state, and the agent card never showed the lifecycle state | no rerun after the action; state not displayed on the card | rerun after success; "Lifecycle state" line on the card | `test_agent_pause_resume_updates_the_page_and_database` (browser) |
| B8 | Low | Settings tables with mixed bool/int/str "value" columns raised `pyarrow.ArrowInvalid` in the server log on every render | `st.dataframe` given a mixed-type column | `_uniform_columns()` in `ui.table()` converts mixed columns to text | `tests/unit/test_dashboard_table.py` |
| B9 | High | Concurrent moves on the same task all applied (5 parallel `submit` calls all succeeded; duplicate history/audit rows; conflicting review outcomes possible) | check-then-write: status was validated before the transaction and written unconditionally | compare-and-set `UPDATE ... WHERE status=?`; a stale move raises `InvalidTransition` and rolls back | `tests/integration/test_concurrency_qa.py` |
| B10 | High | Memory verification: (a) 6 concurrent `verify` calls all applied (duplicate events/audit); (b) a human who read v1 could verify v2 - content edited after they read it became authoritative unseen; (c) concurrent `supersede` crashed with a raw sqlite `IntegrityError` (not an application error) | `_set_status` and `supersede` validated against a stale read and wrote unconditionally | compare-and-set on status AND version in `_set_status`; `supersede` re-reads both entries under the write lock; losers get `ConflictError` | `tests/integration/test_memory_concurrency_qa.py` |
| B11 | High | Budget: 6 concurrent "first" budgets all applied - five were really revisions and skipped the required budget-change approval (6 allocations). Also category limits were validated outside the write lock, and a concurrent double release crashed with a raw sqlite `IntegrityError` | first-vs-revision decided from a read taken before the write lock; release was an unconditional update | decision, spend/reservation floor and category-limit sums re-checked under the write lock; release is compare-and-set (`WHERE status='active'`) and raises `BudgetError` | `tests/integration/test_budget_concurrency_qa.py` (8 tests) |
| B12 | High | Workflows: concurrent `start` (2 applied), `cancel` (6 applied) and `pause` (4 pause events) all succeeded; concurrent `record_outcome` leaked a raw sqlite `IntegrityError` | run status was validated before the transaction and written unconditionally | `_set_run_status(..., expected=)` compare-and-set for start/pause/resume/cancel; outcome duplicate re-checked under the lock | `tests/integration/test_workflow_concurrency_qa.py` (6 tests) |

## Observations (not changed - behaviour is a product decision)
- Cancelling a task without a reason is allowed (the note is optional).
- Past due dates are accepted.
- Duplicate task titles in one project are allowed.
- A running dashboard process keeps old code until restarted (`scripts\stop.bat` / `scripts\start.bat`).
- Memory manager concurrency was fixed and tested in a follow-up (B10).
- Streamlit renders tables on a canvas, so table text cannot be asserted from the DOM; browser tests verify persistence through the database and selectors instead.
- Held up under concurrency without changes: ledger headroom (no overspend), single-use approvals across expenditures, duplicate references, reservation headroom,
  release-vs-spend on one reservation, workflow retry counters (<= max_retries), cancel-vs-start.
- Not tested concurrently: provider activations, scheduler/director plans, audit-chain appends, backups.
