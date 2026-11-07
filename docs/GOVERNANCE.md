# Governance

Roles, principals and the signed-identity model are in `SECURITY.md`; budget rules are in `BUDGET_MANAGEMENT.md`. This
document covers approvals, the policy engine and the audit log, and states exactly where each is enforced.

## Approvals
Categories, default risk and what a request must carry:

| Category | Risk | Extra requirements | Where it is enforced today |
|---|---|---|---|
| `purchase`, `paid_subscription` | medium | project, max amount, currency | `BudgetManager` (actual spend, reservations) |
| `budget_change` | medium | project, max amount (the new total), currency, reason **and** evidence | `BudgetManager.set_approved_budget` for revisions |
| `destructive_op` | high | - | `TaskManager.delete_task`; git policy |
| `protected_git_operation` | high | - | `PolicyManager.check_git` (library; no git write path exists in the app) |
| `external_publish` | critical | - | task / workflow-stage gates (e.g. `publishing_review`) |
| `production_release` | critical | - | task gates |
| `external_api_activation` | critical | reason **and** evidence | **request type only** - policy always denies (no external client exists) |
| `external_data_transfer` | critical | reason **and** evidence | **request type only** - no feature exists |
| `external_communication` | high | reason **and** evidence | **request type only** - no feature exists |

A request records: id and uid, requesting principal, category, subject, `details` (the reason), project, task link, risk,
`evidence` (references), required authority (`required_permission`), expiry, and later the decision (who, when, note) and any
revocation. Risk defaults from the category and **cannot be lowered** (it can be raised). Spend/budget-change approvals
above `STUDIOOS_SPEND_OWNER_THRESHOLD` (default 1000) require an **owner** to decide; smaller ones need `approve_requests`.

Lifecycle: `pending -> approved | rejected | expired`; an approved approval can be **revoked**; it is **single-use** (consumed
atomically with the action it authorizes) and must match category, and for scoped approvals project, amount and currency.
Only a verified human with the required permission can decide or revoke; refusals are audited with `result=denied`.

**Immutability.** The request (category, subject, details, requester, project, amount, risk, evidence, required authority,
expiry) cannot be updated after creation, a decision is final, the decider cannot be altered, records cannot be deleted
(database triggers), and an approval cannot be written as `approved` unless `decided_by` is an active owner/approver operator.
Every step is in the audit log, so the full history is reconstructable.

## Policy engine (`PolicyManager`)
`evaluate(domain, action, ...) -> PolicyDecision(allowed, reason, rule, requires_approval)`; `enforce` raises
`PermissionDenied` (or `ApprovalRequired` when the missing piece is an approval) and audits denials (and allowed outcomes for
sensitive domains). **Anything not configured is denied.**

| Domain.action | Rule | Wired into |
|---|---|---|
| `agent.execute_task` | verified human operator or system only; never an agent; agent `ready`; project active | `AgentRuntime.execute` |
| `task.schedule` | project active, agent ready, valid gate for gated tasks | `Scheduler` |
| `spending.record`, `spending.reserve` | verified human with `record_expenditure`; project active | `BudgetManager` |
| `budget.change` | `approve_budget`; a revision needs an approval | `BudgetManager.set_approved_budget` |
| `provider.use` | provider `AVAILABLE`; an external provider needs a project grant AND a live activation (unexpired, unrevoked, calls left) | `ExecutionAdapter.run` (and the per-call gate in `ProviderActivation.authorize`) |
| `project.modify` | project active | *evaluate-only* |
| `data.read_memory` | project/agent isolation | *evaluate-only* (isolation is enforced inside `MemoryManager` queries) |
| `filesystem.read` | allowed roots (`FileAccessPolicy`) | *evaluate-only* (services call `FileAccessPolicy` directly) |
| `git.operate` | read-only allowed; protected/destructive need approvals | *evaluate-only* (`check_git` is the enforcing helper) |
| `unity.record_build` | verified human with `operate` | *evaluate-only* (`UnityRecords` enforces the same rule) |
| `publishing.publish` | always denied (not implemented) | *evaluate-only* |
| `external.*` | always denied (not implemented) | *evaluate-only* |

"Evaluate-only" rules exist and are tested but the owning service enforces the same rule itself; they are not yet routed
through `enforce`. That is a known consolidation gap (see `PHASE_STATUS.md`).

## Audit log
`audit_log` is append-only (triggers). Each entry has: id and uid, timestamp, actor principal (name, type
`user/agent/system`, and `actor_verified`), action, resource (`entity_type`/`entity_id`), `project_id`, `result`
(`success/denied/failure`), category and redacted metadata. Recorded: user decisions, agent actions and messages, task
changes, workflow transitions and scheduler runs, budget changes/expenditure/reservations/rejections, approval requests,
decisions, refusals, revocations and consumption, memory writes/verification/supersession/conflicts, provider/policy
denials, authentication failures and lockouts, lifecycle changes, configuration changes. A plain-string actor is stored but
marked unverified.

## Central policy enforcement inventory (Prompt 2 continuation)
`PolicyManager` is default-deny (an unconfigured domain/action is refused and audited) and every decision it makes about a
sensitive action is auditable. **27 rules.** This table lists where each is *enforced* (i.e. the service calls `enforce`, so
the action cannot happen without the decision) as of this review. Regression tests: `tests/security/test_policy_enforcement.py`.
| Rule | Enforced in | Notes |
|---|---|---|
| `provider.use` | `ExecutionAdapter.run` | status gate + external providers need an approved activation; denial = failed execution, audited |
| `filesystem.read` | `PolicyManager.resolve_path` (the only door): `UnityRecords`, `MemoryManager.import_markdown_file`, `unity_validate/inspect`, `UnityRegistry.register` | verified non-agent operator required; a test fails if any other file calls `fs.resolve` |
| `git.operate` | `GitInspector.bind(policy, principal)` | agents refused; destructive/protected commands need approvals; the read-only allowlist still applies |
| `unity.record_build` | `UnityRecords.record_build` / `ingest_test_results` | human + project capability; plain-name actors no longer accepted |
| `project.modify` | `TaskManager.set_project_status` | verified human; membership; strings refused |
| `data.read_memory` | `MemoryManager.retrieve(principal=...)` | **only when the caller passes its principal** (dashboard does); in-process infrastructure (runtime context building) omits it and stays project-scoped |
| `agent.execute_task` | `AgentRuntime.execute` | unchanged |
| `spending.record/reserve`, `budget.change` | `BudgetManager` | membership added (record/reserve = operate, budget change = review) |
| `unity.register/inspect/asset_update/execute`, `release.prepare/mark_candidate` | registry, runner, release service | |
| `production.{view,contribute,operate,review,execute,admin}` | deliverables, quality gates, recovery, release (items/attach/approve), projects service, scheduler, director, provider activation | project capability gate |
| `task.schedule` | `Scheduler.evaluate_task` | evaluation (not enforcement: the scheduler acts on the result) |
| `publishing.publish`, `external.*` | `ReleaseService.publish` | always denied: no implementation exists |

**Not routed through `PolicyManager` (service-local authorization only: verified principal + `identity.require_human`):**
approval decisions/revocations/requests, agent lifecycle changes, memory create/update/review/verify/supersede/conflict
resolution (reads and imports are policy-routed), task review transitions and approval-requirement changes, execution attestation and
verification, workflow run controls, operator management, settings (log level, backup, demo data). These checks are tested but
they are not decided by the central engine, so **centralized enforcement is NOT complete** and Phase 4 stays PARTIALLY COMPLETE.

**Read paths that take an optional principal (audit after the continuation):** `MemoryManager.retrieve`, `Scheduler.preview`,
`Director.plan_objective` enforce project membership (`data.read_memory` / `production.view`) only when the caller passes a principal.
Without one they are trusted in-process infrastructure and are NOT membership-checked; the dashboard passes the signed-in principal
(a signed-out visitor has none, but the project pickers already hide non-open projects from them). Tests:
`tests/security/test_audit_gaps.py`. Mutating scheduler/director entry points (`Scheduler.run`, `Director.instantiate`) always require a
verified principal and the `production.execute` / `production.operate` project capability; agents and signed-out callers are refused.
Direct service calls that skip the dashboard still hit the same checks, with the exceptions listed above.

## Per-project authorization (migration 012)
* Each project is `open` (legacy: global permissions only) or `members` (explicit membership required). Projects created through
  the product (`ProjectService.create_project`) are `members` with the creator as owner; projects that existed before, or are created
  by internal code (`TaskManager.create_project`), stay `open` until a project owner or the studio owner switches them.
  Open projects are shown with a warning on the Projects page.
* Roles and capabilities (a global permission is **also** always required by the calling service):
| Role | view | contribute | operate | execute | review | admin | own |
|---|---|---|---|---|---|---|---|
| viewer | x | | | | | | |
| reviewer | x | | | | x | | |
| operator | x | x | x | x | | | |
| admin | x | x | x | x | x | x | |
| owner | x | x | x | x | x | x | x |
* Membership changes (`ProjectAccess.add_member/set_role/remove_member/set_access_mode`) need project `admin`; granting or touching
  `admin`/`owner` needs a project owner; a project always keeps one owner; every change is audited and written to the append-only
  `project_member_events`; denials are audited.
* **Studio administration is separate:** the global studio owner may administer membership and access mode of any project, but gets no
  view/operate/review/execute rights on a members-only project unless they are a member.
* Agents never have membership: in a members-only project an agent may only view/contribute while it has an open task assigned there.
  System principals (scheduler, director) are trusted infrastructure.
* Enforcement points: policy rules with a project (`PROJECT_CAPS`), `production.*` gates, `memory.retrieve(principal=)`, and the dashboard
  (project pickers, overview and approvals hide projects the caller cannot view). Task-level operations in `TaskManager` are now enforced at the service (see the inventory below); not covered:
  (create/assign/transition) still rely on global permissions only.

## Sensitive-operation inventory (pre-commit review; `Central` = decided by a `PolicyManager` rule)
"Project-aware" = membership/role of the project is checked at the service. Tests are the files that exercise the denied path.
| Operation | Central PolicyManager | Service-local enforcement | Project-aware | Tests |
|---|---|---|---|---|
| Task create/update/priority/result/submit/comment/deliverable | no | `TaskManager._authorize` -> `ProjectAccess` (`contribute`), verified principal, agent own-task | members-only: yes; open: no | `test_task_isolation.py` |
| Task assign/reassign/transition/dependencies/archive/delete/refresh | no | same (`operate`); delete also needs an approved `destructive_op` | members-only: yes; open: no | `test_task_isolation.py`, `test_governance.py`, `test_tasks.py` |
| Task review outcome (REVIEW -> completed/revision) | no | `review` capability + `review_tasks` | members-only: yes; open: no | `test_task_isolation.py` |
| Task approval requirement | no | `admin` capability + `change_governance` | members-only: yes; open: no | `test_task_isolation.py`, `test_gate_bypass.py` |
| Task reads (with principal) | no | `view`; agents only own tasks | members-only: yes; open: no | `test_task_isolation.py`, `test_dashboard_continuation.py` |
| Task reads (no principal) | no | none (trusted in-process) | **no** | documented gap |
| Project status change | `project.modify` | verified human | yes | `test_policy_enforcement.py` |
| Provider use | `provider.use` | adapter denies as failed execution | no | `test_policy_enforcement.py` |
| Filesystem path resolution | `filesystem.read` via `resolve_path` | `FileAccessPolicy` | optional | `test_policy_enforcement.py`, `test_filesystem.py` |
| Git operations | `git.operate` | allowlist + redaction | no | `test_policy_enforcement.py`, `test_git_redaction.py` |
| Memory read (with principal) | `data.read_memory` | project scope | yes | `test_policy_enforcement.py` |
| Memory read (no principal) | no | project-scoped query only | no | documented gap |
| Memory create/update/review/verify/supersede/conflicts | no | `require_human` + permission, trust derived from principal | **no** | `test_memory_ii.py`, `test_governance_ii.py` |
| Approval request/decide/revoke | no | `require_human` + permission, scoped single-use gates | **no** (approvals carry a project id but decisions are not membership-checked) | `test_governance.py`, `test_gate_bypass.py` |
| Budget / spending | `spending.*`, `budget.change` | headroom + scoped approval | yes | `test_budget_controls.py`, `test_project_access.py` |
| Production (deliverables, gates, release, recovery, provider activation) | `production.*` | service gates | yes | `test_project_access.py`, `test_continuation.py`, `test_audit_gaps.py` |
| Unity register/inspect/assets/execute/record_build | `unity.*` | allowlist, task-bound runs | yes | `test_policy_enforcement.py`, `test_unity_phase7.py` |
| Scheduler run / Director instantiate | `production.execute` / `production.operate` | verified principal | yes | `test_audit_gaps.py` |
| Scheduler preview / Director plan (no principal) | no | none | **no** | documented gap |
| Agent lifecycle (activate/pause/disable) | no | `require_human`; restricting moves open to agents | **no** | `test_agent_workforce.py`, `test_agents.py` |
| Execution attestation/verification | no | `require_human` (attest_ai / verify_results) | **no** | `test_execution.py` |
| Workflow run controls (start/pause/resume/cancel/retry/recover) | no | task effects go through `TaskManager` (members-only checked); run-level status changes themselves **not verified** to be membership-checked | partly | `test_workflows.py` |
| Agent messaging / delegation | no | sender must be assigned the parent task; sub-task created by the agent, submitted by a system principal | no | `test_agent_workforce.py` |
| Operator management, settings, backup | no | `require_human` + owner permissions | n/a (studio level) | `test_identity.py` |
| Publishing / external API | `publishing.*`, `external.*` | always denied | n/a | `test_policy_enforcement.py` |

**Centralized governance is NOT complete.** Task operations are authorized locally through `ProjectAccess`; approvals, memory writes, agent
lifecycle, attestation, workflow controls, operators/settings and the principal-less reads are not routed through `PolicyManager` and,
except where stated, not project-aware.

## Phase 9 inventory (current state; supersedes the earlier "service-local" lists where they differ)
`PolicyManager` now decides **26 domain rules** (`enforce`) and **25 project actions** (`authorize`; table in
`PROJECT_PERMISSION_MATRIX.md`). Every project action is exercised by a real denial in `tests/security/test_phase9_authorization.py`.
| Operation | Central PolicyManager | Service-local enforcement | Project-aware | Tests |
|---|---|---|---|---|
| Task create/read/update/submit/comment/deliverable/assign/transition/dependency/refresh/archive/delete/review/gate | yes: `task.*` (14 keys) | verified principal, agent own-task rule | members-only: yes | `test_phase9_authorization`, `test_task_isolation` |
| Workflow create / run controls / mode | yes: `workflow.create|execute|mode` | agents refused everywhere | yes | `test_phase9_authorization` |
| Memory read / write / review / verify / conflicts | yes: `memory.*`, `data.read_memory` | trust derived from the principal | yes | `test_phase9_authorization`, `test_policy_enforcement` |
| Approval request / decide | yes: `approval.request|decide` (project-bound) | verified requester, separation of duties, scoped single-use | when tied to a project | `test_phase9_authorization`, `test_governance*` |
| Spending / reservation / budget revision | yes: `spending.*`, `budget.change` | exact minor units, headroom, scoped approvals, DB money guards | yes | `test_phase9_money`, `test_budget_controls` |
| Production, release, recovery, Unity, provider activation | yes: `production.*`, `unity.*`, `release.*` | task-bound runs, bounded retries, confirmation for non-idempotent work | yes | `test_continuation`, `test_audit_gaps`, `test_phase9_recovery` |
| Provider use / project provider grants | yes: `provider.use`, `production.admin` | per-project grant, activation always refuses | yes | `test_phase9_providers` |
| Filesystem / git | yes: `filesystem.read`, `git.operate` | allowlists, redaction | optional | `test_policy_enforcement` |
| Project membership, access mode, open -> members transition | `ProjectAccess` (own engine, audited) | owner/admin rules, last-owner protection, atomic transition | yes | `test_project_access`, `test_phase9_transition` |
| Reports (project, studio, quality) | via `task.read` | aggregates cover only viewable projects | yes | `test_phase9_reports` |
| Security / governance / health read models | local (`manage_operators` or verified human) | limited to viewable projects; no credential material | yes | `test_dashboard_phase9` |
| Operator administration and sessions | local (`IdentityService`, `manage_operators`) | self-change guards, last-owner protection, audited | studio level | `test_phase9_identity_audit` |
| Agent lifecycle | local (`require_human` or `system:registry`) | no caller-controlled bypass flag | no | `test_phase9_authorization`, `test_agent_workforce` |
| Execution attestation / verification | local (`attest_ai` / `verify_results`) | agents never attest | no | `test_execution` |
| Settings, backups, workflow-definition registration | local (verified human / startup) | - | no | `test_identity`, `test_core` |

**Centralized governance is still not 100%:** agent lifecycle, attestation/verification, operator/settings administration and
definition registration rely on service-local checks, and legacy `open` projects keep global-permission-only access until an
administrator transitions them. Studio ownership administers membership only (`project.manage_members`); it grants no other project right.


## Added in the final campaign
* **Project actions** (default deny, generated list in `PROJECT_PERMISSION_MATRIX.md`): `workflow.outcome` (review, human only), `director.plan`
  (contribute, human only), `director.decide_plan` (review + `approve_requests`, human only), `director.instantiate` (operate, human only).
* **Studio actions** (`AUTHORIZATION_INVENTORY.md`): `backup.create|verify|list|restore|retention` (restore and retention: owner only), plus the
  operator, agent-lifecycle, settings, workflow-definition and audit actions added in WP2.
* **Plans:** `propose_plan` -> `decide_plan` (a person with approval rights; final) -> `instantiate_plan` (once; re-checked against the current
  definition version and blockers). **Outcomes:** `record_outcome` by a verified human with review rights; rework is bounded.
* **Provider activation:** `request_activation` (two critical approvals) -> decided by a human -> `activate` by an owner who administers the
  project (consumes both approvals; call budget 1-1000, lifetime <= 24 h) -> every call is gated and audited; `revoke_activation` by a project admin.
