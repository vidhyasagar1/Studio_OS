# Task Management

## States
`draft -> pending -> ready -> assigned -> in_progress -> review -> completed`, plus `blocked`, `revision_required`,
`failed` (a retry goes back to `pending`) and `cancelled`. Terminal: `completed`, `cancelled`.

Mapping to the Prompt-1 vocabulary (no conflicting states were added): CREATED = `draft` · PLANNED = `pending` ·
READY / ASSIGNED / IN_PROGRESS / REVIEW / COMPLETED / BLOCKED / FAILED / CANCELLED = same names ·
**WAITING_APPROVAL is derived, not a state**: `waiting_approval()` lists gated tasks that are ready/assigned and have no
valid approval yet, with their pending approval requests · **ARCHIVED is a soft flag** (`archived_at`) on a finished task.

## Operations
Create, read, update (title, description, priority, criteria, deliverables, due date), `assign`, `reassign` (reason
required, leaves a comment and audit entry), `set_priority`, deadlines (`due_date`, `overdue_before` filter), dependencies,
`add_comment`, `attach_deliverable`, `archive_task`, search/filter (`text`, status, assignee, priority, project,
overdue, `include_archived`), history (`task_history`) and audit.

* **Submit** needs at least one acceptance criterion.
* **Delete** exists only for drafts and needs an approved `destructive_op` approval. Everything else is cancelled or
  archived, never erased.
* **Archive** needs a verified human (`operate`), only for completed/cancelled/failed tasks, with a reason. Archived tasks
  are hidden by default and read-only (no edits, comments, deliverables or transitions).
* **Comments** are append-only; the author type (`user/agent/system`) comes from the principal; a plain-string author is an
  unverified label.
* **Deliverables** are *references* (a path inside the project, an execution id, a label). Nothing is read, copied or
  uploaded, and attaching does not mean accepted.

## Governance on transitions
* Review outcomes (`review -> completed/revision_required`) need a verified human with `review_tasks`; agents cannot
  complete their own work.
* Starting a gated task consumes a valid approval; the gate can only be changed by an owner through
  `set_approval_requirement` (see `GOVERNANCE.md`). `update_task` rejects it.
* Dependencies must be completed before `ready/assigned/in_progress`; cycles and cross-project dependencies are rejected.
* `refresh(project_id)` auto-blocks tasks whose dependencies failed/were cancelled, un-blocks recovered ones, and promotes
  satisfied ones.

## Readiness and graph data
`readiness(task_id)` -> `{ready, unmet, blocked_by, reasons}`. `dependency_graph(project_id)` -> `nodes`, `edges`
(prerequisite -> dependent), `ready`, `blocked`, `order` (topological). These are data for a future visualization; the
dashboard does not draw the graph yet.

## History
Every transition is stored (actor, note, time) and audited with the project id. History, comments and deliverables
persist across restarts (tested with a file database).
