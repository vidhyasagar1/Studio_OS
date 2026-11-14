# Authorization inventory

Generated from the code by `studioos.governance.inventory`; `tests/security/test_authorization_inventory.py` fails if this file drifts or if
a central key has no enforcement point. Three layers: **project actions** (`PolicyManager.authorize`), **studio actions**
(`PolicyManager.authorize_studio`) and **domain rules** (`PolicyManager.enforce`). All three are default deny and audited.
Denial behaviour: a refused call raises `PermissionDenied` (or `AuthenticationError` for an unverified principal) and records
`policy.<key>` with result `denied` and the reason; allowed sensitive actions record `policy.<key>` with result `success`.
Every key has a negative test (`test_phase9_authorization.py`, `test_wp2_studio_actions.py`, `test_policy_enforcement.py`).

<!-- inventory:start -->
| Kind | Key | Requires | Principals | Enforced in (service files) |
|---|---|---|---|---|
| project action | `task.read` | project capability `view` | human member, agent on its own task, system | `governance/project_access.py`, `providers/activation.py`, `studio/director.py`, `studio/report_manager.py`, `studio/scheduler.py`, `tasks/task_manager.py` |
| project action | `task.create` | project capability `contribute` + global `operate` | human member, agent on its own task, system | `governance/project_access.py`, `tasks/task_manager.py` |
| project action | `task.update` | project capability `contribute` + global `operate` | human member, agent on its own task, system | `governance/project_access.py`, `tasks/task_manager.py` |
| project action | `task.submit` | project capability `contribute` + global `operate` | human member, agent on its own task, system | `tasks/task_manager.py` |
| project action | `task.comment` | project capability `contribute` + global `operate` | human member, agent on its own task, system | `tasks/task_manager.py` |
| project action | `task.deliverable` | project capability `contribute` + global `operate` | human member, agent on its own task, system | `tasks/task_manager.py` |
| project action | `task.assign` | project capability `operate` + global `operate` | human member, agent on its own task, system | `governance/project_access.py`, `tasks/task_manager.py` |
| project action | `task.transition` | project capability `operate` + global `operate` | human member, agent on its own task, system | `tasks/task_manager.py` |
| project action | `task.dependency` | project capability `operate` + global `operate` | human member, agent on its own task, system | `tasks/task_manager.py` |
| project action | `task.refresh` | project capability `operate` + global `operate` | human member, agent on its own task, system | `tasks/task_manager.py` |
| project action | `task.archive` | project capability `operate` + global `operate` | human member, system | `tasks/task_manager.py` |
| project action | `task.delete` | project capability `operate` + global `operate` | human member, system | `tasks/task_manager.py` |
| project action | `task.review` | project capability `review` + global `review_tasks` | human member, system | `governance/project_access.py`, `tasks/task_manager.py` |
| project action | `task.set_gate` | project capability `admin` + global `change_governance` | human member, system | `tasks/task_manager.py` |
| project action | `task.remove` | project capability `operate` + global `operate` | human member, system | `studio/deletion.py` |
| project action | `project.delete` | project capability `admin` + global `operate` | human member, system | `studio/deletion.py` |
| project action | `release.remove_plan` | project capability `operate` + global `operate` | human member, system | `studio/deletion.py` |
| project action | `milestone.remove` | project capability `operate` + global `operate` | human member, system | `studio/deletion.py` |
| project action | `workflow.create` | project capability `operate` + global `operate` | human member, system | `governance/project_access.py`, `workflows/workflow_engine.py` |
| project action | `workflow.execute` | project capability `execute` + global `operate` | human member, system | `governance/project_access.py`, `workflows/workflow_engine.py` |
| project action | `workflow.mode` | project capability `execute` + global `operate` | human member, system | `workflows/workflow_engine.py` |
| project action | `workflow.outcome` | project capability `review` + global `review_tasks` | human member, system | `workflows/workflow_engine.py` |
| project action | `director.plan` | project capability `contribute` + global `operate` | human member, system | `studio/director.py` |
| project action | `director.decide_plan` | project capability `review` + global `approve_requests` | human member, system | `studio/director.py` |
| project action | `director.instantiate` | project capability `operate` + global `operate` | human member, system | `studio/director.py` |
| project action | `memory.read` | project capability `view` | human member, agent on its own task, system | `governance/project_access.py`, `memory/memory_manager.py` |
| project action | `memory.write` | project capability `contribute` + global `operate` | human member, agent on its own task, system | `governance/project_access.py`, `memory/memory_manager.py` |
| project action | `memory.review` | project capability `review` + global `operate` | human member, system | `memory/memory_manager.py` |
| project action | `memory.verify` | project capability `review` + global `verify_memory` | human member, system | `memory/memory_manager.py` |
| project action | `approval.decide` | project capability `review` + global `approve_requests` | human member, system | `governance/approval_manager.py` |
| project action | `execution.attest` | project capability `review` + global `attest_ai` | human member, system | `agents/execution_adapter.py` |
| project action | `execution.verify` | project capability `review` + global `verify_results` | human member, system | `agents/execution_adapter.py` |
| project action | `approval.request` | project capability `contribute` | human member, agent on its own task, system | `governance/approval_manager.py` |
| studio action | `operator.create` | global `manage_operators` | human; system: none; agents: never | `core/identity.py` |
| studio action | `operator.deactivate` | global `manage_operators` | human; system: none; agents: never | `core/identity.py` |
| studio action | `operator.reactivate` | global `manage_operators` | human; system: none; agents: never | `core/identity.py` |
| studio action | `operator.set_role` | global `manage_operators` | human; system: none; agents: never | `core/identity.py` |
| studio action | `operator.revoke_sessions` | global `manage_operators` | human; system: none; agents: never | `core/identity.py` |
| studio action | `operator.inspect` | global `manage_operators` | human; system: none; agents: never | `core/identity.py` |
| studio action | `operator.sessions` | global `manage_operators` | human; system: none; agents: never | `core/identity.py` |
| studio action | `agent.lifecycle.restore` | global `operate` | human; system: system:registry; agents: never | `agents/lifecycle.py` |
| studio action | `agent.lifecycle.runtime_move` | global `operate` | human; system: any component; agents: never | `agents/lifecycle.py` |
| studio action | `audit.verify` | global `manage_operators` | human; system: any component; agents: never | `governance/audit_manager.py` |
| studio action | `audit.checkpoint` | global `manage_operators` | human; system: system:audit/backup; agents: never | `governance/audit_manager.py` |
| studio action | `audit.export` | global `manage_operators` | human; system: none; agents: never | `governance/audit_manager.py` |
| studio action | `backup.create` | global `operate` | human; system: system:backup; agents: never | `core/backup_service.py` |
| studio action | `backup.verify` | global `operate` | human; system: none; agents: never | `core/backup_service.py` |
| studio action | `backup.list` | global `operate` | human; system: none; agents: never | `core/backup_service.py` |
| studio action | `backup.restore` | global `change_governance` | human; system: none; agents: never | `core/backup_service.py` |
| studio action | `backup.retention` | global `change_governance` | human; system: none; agents: never | `core/backup_service.py` |
| studio action | `settings.log_level` | global `operate` | human; system: none; agents: never | `studio/orchestrator.py` |
| studio action | `settings.demo_data` | global `operate` | human; system: none; agents: never | `studio/orchestrator.py` |
| studio action | `workspace.reset` | global `change_governance` | human; system: none; agents: never | `studio/deletion.py` |
| studio action | `workflow.register_definitions` | global `change_governance` | human; system: system:workflow; agents: never | `workflows/workflow_engine.py` |
| domain rule | `agent.execute_task` | rule-specific (see PolicyManager) | see rule | `agents/runtime.py` |
| domain rule | `budget.change` | rule-specific (see PolicyManager) | see rule | `governance/budget_manager.py` |
| domain rule | `data.read_memory` | rule-specific (see PolicyManager) | see rule | `memory/memory_manager.py` |
| domain rule | `external.activate_api` | rule-specific (see PolicyManager) | see rule | placeholder: always denies an unimplemented feature |
| domain rule | `external.communicate` | rule-specific (see PolicyManager) | see rule | placeholder: always denies an unimplemented feature |
| domain rule | `external.transfer_data` | rule-specific (see PolicyManager) | see rule | placeholder: always denies an unimplemented feature |
| domain rule | `filesystem.read` | rule-specific (see PolicyManager) | see rule | `integrations/unity/records.py`, `memory/memory_manager.py`, `studio/orchestrator.py` |
| domain rule | `git.operate` | rule-specific (see PolicyManager) | see rule | `integrations/git/__init__.py` |
| domain rule | `production.admin` | rule-specific (see PolicyManager) | see rule | `providers/activation.py`, `studio/projects.py` |
| domain rule | `production.contribute` | rule-specific (see PolicyManager) | see rule | `production/deliverables.py` |
| domain rule | `production.execute` | rule-specific (see PolicyManager) | see rule | `studio/scheduler.py` |
| domain rule | `production.operate` | rule-specific (see PolicyManager) | see rule | `production/quality.py`, `production/recovery.py`, `production/release.py`, `studio/director.py`, `studio/projects.py` |
| domain rule | `production.review` | rule-specific (see PolicyManager) | see rule | `production/deliverables.py`, `production/release.py` |
| domain rule | `project.modify` | rule-specific (see PolicyManager) | see rule | `tasks/task_manager.py` |
| domain rule | `provider.use` | rule-specific (see PolicyManager) | see rule | `agents/execution_adapter.py` |
| domain rule | `publishing.publish` | rule-specific (see PolicyManager) | see rule | `production/release.py` |
| domain rule | `release.mark_candidate` | rule-specific (see PolicyManager) | see rule | `production/release.py` |
| domain rule | `release.prepare` | rule-specific (see PolicyManager) | see rule | `production/release.py` |
| domain rule | `spending.record` | rule-specific (see PolicyManager) | see rule | `governance/budget_manager.py` |
| domain rule | `spending.reserve` | rule-specific (see PolicyManager) | see rule | `governance/budget_manager.py` |
| domain rule | `task.schedule` | rule-specific (see PolicyManager) | see rule | `studio/scheduler.py` |
| domain rule | `unity.asset_update` | rule-specific (see PolicyManager) | see rule | `integrations/unity/registry.py` |
| domain rule | `unity.execute` | rule-specific (see PolicyManager) | see rule | `integrations/unity/runner.py` |
| domain rule | `unity.inspect` | rule-specific (see PolicyManager) | see rule | `integrations/unity/registry.py` |
| domain rule | `unity.record_build` | rule-specific (see PolicyManager) | see rule | `integrations/unity/records.py` |
| domain rule | `unity.register` | rule-specific (see PolicyManager) | see rule | `integrations/unity/registry.py` |
<!-- inventory:end -->

Notes: `external.*` are deliberate placeholders that always deny features which do not exist (no service calls them by design).
Service-local permission checks (`identity.require_human`) remain as the global-permission layer beneath these decisions; they are not
listed here because they never grant on their own.
