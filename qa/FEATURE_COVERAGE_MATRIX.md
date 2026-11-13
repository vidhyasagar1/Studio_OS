# Feature coverage matrix (what is actually tested, and how)
Legend: **B** = real-browser journey with database checks (`tests/browser/`), **A** = AppTest page tests, **S** = service/security tests,
**C** = concurrency tests, **-** = not tested at this level. "Gap" lists what is NOT covered.

| Module | B | A | S | C | Notes / gap |
|---|---|---|---|---|---|
| Authentication, sessions | yes (fresh profile: 15 URLs, sign-out, refresh, wrong passphrase) | yes | yes | - | TLS/remote hardening not applicable (localhost) |
| Studio Overview | render + click-all | yes | yes (filtered audit, next actions) | - | |
| Projects, members, roles | create/validate/persist, add member, viewer refused | yes | yes (matrix, revoked, forged) | - | |
| Task Management + Kanban | create/submit, board layout at 4 sizes, board=list=metrics | yes | yes (state machine edge cases) | yes | Cancel/edit/dependencies at service level only (no browser click-through) |
| Agents / AI Workforce | pause/resume + DB | yes | yes (lifecycle, filtered workforce/history) | - | Agents are definitions: no real autonomous AI runs; deterministic provider only |
| Workflow Management | init, start, cancel, checkpoint + DB | yes | yes | yes | Stage outcome recording (needs a begun stage + review right) not driven in browser |
| Scheduler | tabs open, viewer cannot run | yes | yes (bounded, never re-runs failed) | - | "Run next task" / autonomous tick not clicked as an operator in browser |
| Studio Director | preview creates nothing, plan creates a run, empty objective refused | yes | yes | - | Plan approvals/instantiate variants not in browser |
| Studio Memory | create, empty key refused, search, viewer cannot write | yes | yes | yes | Verify/supersede/conflict resolution not in browser (service tests only) |
| Budget and Finance | owner sets budget, actual spend refused, viewer cannot change, persistence | yes | yes (minor units, approvals) | yes | Reserve/release/limits with real approvals not in browser |
| Approvals / Governance | request validation, decisions by approver | yes | yes | - | |
| Deliverables | create, empty title refused, submit, separate reviewer approves, author cannot | yes | yes | - | |
| Release management | invalid version refused, plan created, nothing publishes | yes | yes | - | Attach build / clear for publish need a real build run (not available) |
| Quality gates | tab opens | yes | yes | - | Evaluate not clicked in browser |
| Unity integration | render, read-only for viewer | yes | yes (registry, runner, mocks) | - | **No real Unity editor here: real-Unity test skipped (opt-in).** Records/validation tested against disposable folders only |
| Git integration | - | - | yes (read-only inspector) | - | No push/commit feature exists in the product by design |
| AI providers | - | yes | yes (fail closed, mocks) | - | **Live provider tests skipped (paid, need keys): not claimed as passing** |
| Audit log / chain | System Health tab | yes | yes (chain, anchor, crash between appends) | - | |
| Backup and restore | - | yes | yes (wrong key, mismatch, interrupted restore) | - | Not driven through the browser |
| Security and Access | create operator, viewer refused | yes | yes | - | |
| Reports and Settings | tabs open | yes | yes | - | |
| Data isolation (all data types) | cross-project, 5 pages | 49 marker cases | scoped reads: deliverables, releases, quality, Unity, recovery, budget, workflows, scheduler, executions, milestones, members, agent history, memory review, audit events | - | See `SECURITY_REPORT.md` for what is still unverified |
