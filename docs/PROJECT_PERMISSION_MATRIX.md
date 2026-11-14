# Project permission matrix

Generated from the code (`ProjectAccess`, `PolicyManager.PROJECT_ACTIONS`); `tests/unit/test_phase9_docs.py` fails if this file drifts.
A global studio permission is **also** required for humans where a column says so; an agent is limited to its own assigned task.

## Roles and capabilities (members-only projects)
<!-- matrix:start -->
| Fine capability | Coarse group | viewer | reviewer | operator | admin | owner |
|---|---|---|---|---|---|---|
| `agent.manage` | admin |  |  |  | x | x |
| `budget.manage` | admin |  |  |  | x | x |
| `budget.read` | view | x | x | x | x | x |
| `memory.read` | view | x | x | x | x | x |
| `memory.write` | contribute |  |  | x | x | x |
| `project.archive` | own |  |  |  |  | x |
| `project.manage_members` | admin |  |  |  | x | x |
| `project.read` | view | x | x | x | x | x |
| `project.update` | admin |  |  |  | x | x |
| `task.assign` | operate |  |  | x | x | x |
| `task.create` | contribute |  |  | x | x | x |
| `task.read` | view | x | x | x | x | x |
| `task.review` | review |  | x |  | x | x |
| `task.update` | contribute |  |  | x | x | x |
| `unity.execute` | execute |  |  | x | x | x |
| `unity.inspect` | view | x | x | x | x | x |
| `workflow.create` | operate |  |  | x | x | x |
| `workflow.execute` | execute |  |  | x | x | x |

| Coarse capability | Fine capabilities it contains |
|---|---|
| `view` | `budget.read`, `memory.read`, `project.read`, `task.read`, `unity.inspect` |
| `contribute` | `memory.write`, `task.create`, `task.update` |
| `operate` | `task.assign`, `workflow.create` |
| `execute` | `unity.execute`, `workflow.execute` |
| `review` | `task.review` |
| `admin` | `agent.manage`, `budget.manage`, `project.manage_members`, `project.update` |
| `own` | `project.archive` |

Agents (in a members-only project, and only while assigned an open task there): `contribute`, `view` groups only.
<!-- matrix:end -->

Roles: **owner** (everything, including archive and granting admin/owner), **admin** (everything except archive; may grant viewer,
reviewer, operator), **operator** (read, create/update tasks, assign, workflow create/execute, memory write, Unity execute),
**reviewer** (read + review), **viewer** (read only). A project always keeps at least one owner.

## Legacy `open` projects
Any verified operator with the global permission passes the project layer (plain-string actors are still accepted there) until an
administrator runs the controlled transition to `members`. Agents are still confined to their own tasks in open projects.

## Studio ownership is not project membership
The studio owner (global `owner` role) may administer **membership** and the access mode of any project (`project.manage_members`). They
have no implicit read/operate/review/execute rights, and cannot change gates, execution mode, provider grants or activation without being
a project admin.

## Policy actions (central decisions, `PolicyManager.authorize`)
<!-- actions:start -->
| Action key | Project capability | Global permission (humans) | Agents | Audited when allowed | Purpose |
|---|---|---|---|---|---|
| `task.read` | view | - | may (own task) | no | read a task, its history, comments, deliverables, readiness |
| `task.create` | contribute | operate | may (own task) | no | create a task |
| `task.update` | contribute | operate | may (own task) | no | edit task fields, priority, result |
| `task.submit` | contribute | operate | may (own task) | no | submit a draft task |
| `task.comment` | contribute | operate | may (own task) | no | add a comment |
| `task.deliverable` | contribute | operate | may (own task) | no | attach a deliverable reference |
| `task.assign` | operate | operate | may (own task) | no | assign or reassign a task |
| `task.transition` | operate | operate | may (own task) | no | change task status (not a review outcome) |
| `task.dependency` | operate | operate | may (own task) | no | add or remove a task dependency |
| `task.refresh` | operate | operate | may (own task) | no | auto-block / promote tasks of a project |
| `task.archive` | operate | operate | never | yes | archive a finished task |
| `task.delete` | operate | operate | never | yes | delete a draft task (also needs an approval) |
| `task.review` | review | review_tasks | never | yes | decide a review (completed / revision required) |
| `task.set_gate` | admin | change_governance | never | yes | change a task's approval requirement |
| `task.remove` | operate | operate | never | yes | delete a task (purge or tombstone; confirmation and reason required) |
| `project.delete` | admin | operate | never | yes | delete a project (purge or tombstone; typed name and reason required; legacy open projects also need the studio owner) |
| `release.remove_plan` | operate | operate | never | yes | delete a draft or rejected release plan |
| `milestone.remove` | operate | operate | never | yes | delete a project milestone |
| `workflow.create` | operate | operate | never | no | initialize a workflow run |
| `workflow.execute` | execute | operate | never | no | start/pause/resume/cancel/recover a run, begin/fail/retry a stage |
| `workflow.mode` | execute | operate | never | yes | change a run's execution mode |
| `workflow.outcome` | review | review_tasks | never | yes | record the outcome of a completed workflow stage (decides skip / rework) |
| `director.plan` | contribute | operate | never | yes | store a Studio Director plan (rule-based or AI-assisted proposal) |
| `director.decide_plan` | review | approve_requests | never | yes | approve or reject a stored director plan |
| `director.instantiate` | operate | operate | never | yes | create the workflow run from an APPROVED plan |
| `memory.read` | view | - | may (own task) | no | read project memory |
| `memory.write` | contribute | operate | may (own task) | no | create or edit project memory |
| `memory.review` | review | operate | never | yes | accept an unverified memory entry as reviewed |
| `memory.verify` | review | verify_memory | never | yes | review/verify/supersede project memory, resolve conflicts |
| `approval.decide` | review | approve_requests | never | yes | decide or revoke an approval tied to a project |
| `execution.attest` | review | attest_ai | never | yes | attest that a human-run AI produced an output |
| `execution.verify` | review | verify_results | never | yes | verify an execution result |
| `approval.request` | contribute | - | may (own task) | no | request an approval for a project |
<!-- actions:end -->

Other central rules (`PolicyManager.enforce`) cover provider use, filesystem, git, Unity, spending, budget change, release,
publishing and external actions; they also apply the project capability listed in `PROJECT_CAPS`. Unknown actions are denied and audited.
