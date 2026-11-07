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

## Observations (not changed - behaviour is a product decision)
- Cancelling a task without a reason is allowed (the note is optional).
- Past due dates are accepted.
- Duplicate task titles in one project are allowed.
- A running dashboard process keeps old code until restarted (`scripts\stop.bat` / `scripts\start.bat`).
