# Dashboard (Phase 6)

Streamlit, localhost only, dark theme (`.streamlit/config.toml`: charcoal/navy background, violet accent). Pages are thin: they
call services (`o.insights`, `o.projects`, `o.unity_registry`, `o.deliverables`, `o.quality`, `o.releases`, ...). Every
action is authorized and audited by the service; the page only decides what to show. Sign in from the sidebar; signed out or
`viewer` = read-only (no action buttons are rendered).

| # | Page (`dashboard/views/`) | Shows | Actions (service) | Status |
|---|---|---|---|---|
| 1 | Studio Overview (`overview.py`) | studio name (`STUDIOOS_STUDIO_NAME`), active projects, per-project health with reasons, task totals/completed/blocked, pending approvals, budget utilization (n/a until a budget is approved), recent decisions, recent audit events, production warnings, next actions | none | COMPLETE |
| 2 | Projects (`projects.py`) | access mode and members with history; list with genre/platform/engine/stage/mode/health/budget, description, milestones, team (agents with open tasks), workflow progress, Unity read-only validation | create (members-only, creator = owner), edit profile, milestones, status, execution mode, manage members (`ProjectService`, `ProjectAccess`) | COMPLETE |
| 3 | AI Workforce (`agents.py`) | all 14 agents: role, capabilities, lifecycle state, current task, last execution, execution history, provider status, permissions, instructions (plain text) | activate / deactivate / pause / resume (`AgentRegistry`) | COMPLETE. "Runs real AI" is always False |
| 4 | Task Management (`tasks.py`) | list and board views, priority, status, assignee, dependencies, due dates, blockers, approval state, history, executions | create, assign, transition, approval requirement (owner) | COMPLETE |
| 5 | Workflow Management (`workflows.py`) | templates, runs, current stage, per-stage status/dependencies/recovery state, failed stages, event history | initialize, start/pause/resume/cancel, begin/retry/recover | COMPLETE |
| 6 | Governance and Approvals (`approvals.py`) | pending and history, requester, action, risk, evidence, decision, audit trail | approve/reject/revoke (verified human with permission only), request | COMPLETE |
| 7 | Budget and Finance (`budget.py`) | approved, allocated, planned (proposed), committed (reserved), actual, remaining, by category, ledger, rejections, pending expenditure approvals | set budget, plan, record actual, usage | COMPLETE (reservations and category limits can be *viewed*; creating them is Python-API only) |
| 8 | Studio Memory (`memory.py`) | studio/project/agent memory, full-text search (FTS5, ranked), verification status and history, provenance, versions, due-for-review, conflict side-by-side | create, edit, review, verify (verify_memory), supersede, resolve/dismiss conflicts | COMPLETE for the specified controls; agents cannot certify |
| 9 | Production and Unity (`production.py`) | Unity registration/validation/health, scene and asset manifests, C# inventory, packages, asset manifest with review state, Unity runs (builds/tests), deliverables with version/review history, quality gates, release plans | register, inspect, plan/advance assets, run build/tests (only when enabled), deliverable create/submit/review, evaluate gates, release plan steps | COMPLETE (execution buttons only appear when Unity execution is configured) |
| 11 | Scheduler and Studio Director (`studio_control.py`) | Director plan preview (rule-based; stages, agents, readiness, approvals, blockers, rough hours, optional cost, hand-offs), workflow runs, read-only scheduler preview (eligible / blocked with reasons), execution and decision history, assignments, failed/stalled tasks, partial work, checkpoints (validated) | create workflow from a plan, run controls, file approval requests, run ONE task, assign/reassign, retry/resume (idempotency confirmation), cancel | COMPLETE for these controls; no background scheduling UI because no daemon exists |
| 12 | Governance Overview (`governance_overview.py`) | pending approvals, approval history, policy decisions, budget and reservations for the projects the caller may view | none (read-only; `o.security.governance`) | COMPLETE |
| 13 | Security and Access (`security_access.py`) | project access overview and membership history; for studio owners: security events, denials, failed sign-ins, audit-chain status, operators and sessions | create operator, change role, disable / re-enable, end sessions (confirmation required; `IdentityService`) | COMPLETE for these controls; real-browser verified for role restrictions |
| 14 | System Health (`system_health.py`) | checks, schema/migrations, agents, workflows, executions, Unity configuration (never claims real validation), backups with integrity, audit chain | none (read-only; `o.security.system_health`) | COMPLETE |
| 10 | Reports and Settings (`reports_settings.py`) | progress, agent execution, QA, budget, release readiness, provider status, configuration (no secrets), health | backup, log level, demo data | COMPLETE |

## Security
* `unsafe_allow_html` is used exactly once, for a static CSS constant (enforced by a test). All untrusted text goes through
  `md_escape`, `st.text` or `st.dataframe`.
* `tests/security/test_html_injection.py` and `tests/integration/test_dashboard_phase6.py` seed 12 hostile payloads into projects,
  tasks, deliverables, assets, milestones, memory and approvals and assert the rendered Markdown stays inert on every page.
* File paths typed into the UI pass `FileAccessPolicy` inside the services; the UI never opens a path itself.

## Project visibility
Pickers, overview figures, recent decisions/audit and the approval form only include projects the signed-in operator may view; signed-out visitors see only `open` projects.

## Testing
* Headless `AppTest` (fast, in the normal suite): every page empty/seeded/viewer/operator, hostile payloads, the access, scheduler, recovery and
  memory flows (`tests/integration/test_dashboard*.py`).
* **Real browser (opt-in):** `tests/browser/` drives headless Chrome over the DevTools protocol against the real server
  (`set STUDIOOS_BROWSER_TESTS=1`, then `pytest tests/browser`). It verifies: all 11 pages render without exceptions, sidebar navigation,
  sign-in with a wrong then right passphrase, sign-out and a fresh session after reload, viewer read-only notice, members-only project
  invisible to a signed-out user and a non-member but available to its owner, five hostile payloads (img onerror, script, svg onload,
  javascript: link, iframe srcdoc) never execute (no global flag, title unchanged, no live elements, no dialogs), a form validation error
  is shown, and the server refuses connections on the machine's non-loopback addresses.
  Limits: one browser (Chrome), headless, 8 scenarios; no visual/layout assessment, no cross-browser or accessibility testing. Without the
  environment variable these tests are SKIPPED.
