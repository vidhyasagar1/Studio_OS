# Deleting data in StudioOS

Deletion is a governed, audited operation. It is enforced in the backend (`src/studioos/studio/deletion.py`, `DeletionService`); the
dashboard dialogs only show the inventory and pass your typed confirmation back. Nothing is deleted until you confirm, and **no
file on disk is ever touched** (Unity folders, imported assets and repositories are never removed).

## What "delete" means here
The database refuses, by trigger, to delete append-only history: the budget ledger, approvals, memory versions, task comments,
scheduler decisions, deliverable versions and reviews, membership history and the audit log. A project or task that such history still
points at therefore cannot be removed without weakening those guarantees. So:

* **Purge:** everything the record owns that is safe to remove (dependencies, status history, executions, milestones, release plans,
  quality gates, registrations, usage records, memberships ...) is deleted.
* **Delete outright** when nothing references the record any more; otherwise **tombstone** it: its name and text are scrubbed, it is
  hidden from every view, search, board and access decision, and the history stays intact. The name can be reused.
* The dialog shows the exact result before you confirm (it runs the real purge and rolls it back), including what stays hidden.
* Who deleted what, when and why is written to the audit log (`project.deleted`, `task.deleted`, `workspace.reset` ...). The studio
  owner can still see the history of deleted projects in the audit views.

Real removal of the hidden append-only rows would need a deliberate schema change that relaxes those triggers. That is a governance
decision for the owner and has not been made.

## Who may delete
| Action | Authority (checked in the backend) |
|---|---|
| Delete project | Verified human with `operate` **and** project role admin or owner (members-only project). A legacy OPEN project additionally needs the studio owner (`change_governance`). Studio ownership alone does not grant it on a members-only project. |
| Delete task | `operate` on the task's project (the project is read from the database, never from the caller). Agents and anonymous callers are refused. |
| Delete draft/rejected release plan, milestone | `operate` on the project |
| Reset workspace | Studio owner only |

## Safeguards
* Project: type the exact project name and give a reason (3 to 500 characters). Task, plan, milestone: tick the confirmation and give a reason.
* Blockers refuse the deletion (re-checked inside the write transaction): active workflow runs, executions still running or awaiting a
  human, running Unity runs, tasks in progress, tasks of other projects depending on these tasks (for a task: dependents, a stage of an
  active run).
* Only records of that project are touched; a task id from another project is refused by authorization.
* One transaction per operation: any failure (including failing to write the audit entry) rolls everything back.
* Shared files: registrations belonging to other projects are untouched and listed as "shared" in the inventory.
* Alternatives are offered where deletion is not appropriate: **Archive project**, **Archive task** (finished tasks), cancel (tasks, workflow runs).

## Module decisions
| Module | Delete? | Why / what to use instead |
|---|---|---|
| Projects | Delete (purge + tombstone) | Archive keeps everything. |
| Tasks | Delete | Archive (finished tasks) or cancel. |
| Task dependencies, status history, attached deliverables, executions | Go with the task | They belong to it. |
| Agents and assignments | No | Agents are shared definitions with append-only version and lifecycle history: pause, disable or retire them. An assignment is changed with reassign. |
| Workflow definitions / runs | No (runs are removed only with their project, when no outcome or plan history references them) | Cancel a run. Definitions are immutable versions. |
| Memory entries | No | Append-only version history: supersede or retire. Hidden when their project is deleted. |
| Deliverables and file references | No | Approved content is frozen; versions and reviews are append-only. Task file references go with the task. |
| Release plans | Draft or rejected, without approval | A candidate or cleared plan is governance evidence: reject it. Nothing is ever published. |
| Milestones | Delete | |
| Budget records and reservations | Never | Append-only financial ledger. Release a reservation, record a correction. |
| Scheduler entries | Never | Append-only decision log. |
| Quality records | Only with their project | Gate results are release evidence. |
| Users, sessions, settings, audit log | Never by these operations | |

## Reset workspace (owner only)
Reports and Settings > System tab > **Reset workspace...** shows the complete project inventory first.
Steps, all enforced by the backend: owner authorization; typed phrase `RESET WORKSPACE`; the project count shown must still match; no
blockers; a **verified backup** is created (nothing changes if that fails); then one transaction purges every project and verifies the
final state (no visible projects or tasks, users, sessions, agents, definitions and schema unchanged, no foreign key violations) before it
commits; the audit chain is verified afterwards. Preserved: users and sign-in, settings, agents, workflow definitions, studio-level
memory, the schema, shared assets and unrelated files, and the whole audit history.

Undo: the pre-reset backup (its id is in the audit entry `workspace.reset`) restores to a new file with `scripts\restore.bat <id>`
(see BACKUP_RESTORE.md). Run `scripts\backup.bat` yourself first if you want an additional copy.

Demo data and active workflows: cancel a running workflow run first (the demo project has one); the reset reports it as a blocker.
