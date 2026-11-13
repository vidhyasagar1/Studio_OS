# Feature coverage matrix (what is actually tested, and how)
Legend: **B** = real-browser journey with database checks (`tests/browser/`), **A** = AppTest page tests, **S** = service/security tests,
**C** = concurrency tests, **-** = not tested at this level. "Gap" lists what is NOT covered.

| Module | B | A | S | C | Notes / gap |
|---|---|---|---|---|---|
| Authentication, sessions | yes (fresh profile: 15 URLs, sign-out, refresh, wrong passphrase, **server-side revocation, real 5-minute expiry**) | yes | yes | - | TLS/remote hardening not applicable (localhost) |
| Studio Overview | render + click-all | yes | yes (filtered audit, next actions) | - | |
| Projects, members, roles | create/validate/persist, add member, viewer refused | yes | yes (matrix, revoked, forged) | - | |
| Task Management + Kanban | create, submit, assign, dependency, cancel, invalid transition, selection stays (B15), viewer refused; board layout at 4 sizes, board=list=metrics | yes | yes (state machine edge cases) | yes | There is no UI to edit a task's title/description after creation (not a supported action: documented); priority/due date are set at creation |
| Agents / AI Workforce | pause/resume + DB | yes | yes (lifecycle, filtered workforce/history) | - | Agents are definitions: no real autonomous AI runs; deterministic provider only |
| Workflow Management | init, start, cancel, checkpoint, **stage outcome recorded by the project owner; viewer and reviewer refused** + DB | yes | yes | yes | Stage completion is arranged by a test-only SQL update of the stage task (disposable DB); running a stage's task to completion through agents is covered by service tests |
| Scheduler | tabs open, viewer cannot run, **operator runs exactly one task, work stops at review** + DB | yes | yes (bounded, never re-runs failed) | - | Autonomous tick not clicked in browser |
| Studio Director | preview creates nothing, plan creates a run, empty objective refused | yes | yes | - | Plan approvals/instantiate variants not in browser |
| Studio Memory | create, empty key refused, search, viewer cannot write, **owner verifies, operator cannot, edit = new version, supersede keeps history** | yes | yes | yes | Conflict resolution not in browser (service tests only) |
| Budget and Finance | owner sets budget, actual spend refused, viewer cannot change, persistence, **reserve with a scoped approval (consumed), duplicate reference / no approval / over-maximum refused and recorded, release needs a reason** | yes | yes (minor units, approvals) | yes | Category limits and non-money usage not clicked in browser |
| Approvals / Governance | request validation, decisions by approver | yes | yes | - | |
| Deliverables | create, empty title refused, submit, separate reviewer approves, author cannot | yes | yes | - | |
| Release management | invalid version refused, plan created, nothing publishes | yes | yes | - | Attach build / clear for publish need a real build run (not available) |
| Quality gates | **evaluate clicked, evaluation stored** | yes | yes | - | |
| Unity integration | render, read-only for viewer, **register inside the approved root, forbidden/relative/`..` paths refused, read-only inspection stored (synthetic folder)** | yes | yes (registry, runner, mocks) | - | **Real Unity 2022.3.28f1 IS installed on this machine: the opt-in real validation was run on 2026-11-13 and passed 17/17 steps** (`docs/UNITY_INTEGRATION.md`). Real runs are NOT part of the default suite (opt-in); no real user Unity project was touched |
| Git integration | - | - | yes (read-only inspector) | - | No push/commit feature exists in the product by design |
| AI providers | - | yes | yes (fail closed, mocks) | - | **Live provider tests skipped (paid, need keys): not claimed as passing** |
| Audit log / chain | System Health tab | yes | yes (chain, anchor, crash between appends) | - | |
| Backup and restore | **owner creates a backup in the UI (file appears)**; **server restart keeps the data and requires a new sign-in** | yes | yes (wrong key, mismatch, interrupted restore) | - | Restore is intentionally not offered as a one-click overwrite (new file only); not clicked |
| Security and Access | create operator, viewer refused | yes | yes | - | |
| Reports and Settings | tabs open | yes | yes | - | |
| Data isolation (all data types) | cross-project, 5 pages | 49 marker cases | scoped reads: deliverables, releases, quality, Unity, recovery, budget, workflows, scheduler, executions, milestones, members, agent history, memory review, audit events | - | See `SECURITY_REPORT.md` for what is still unverified |
