# Release Management (Phase 8)

**StudioOS prepares releases. It never publishes, never touches Steam or any account, and has no Steam credentials or API
client.** `ReleaseService.publish()` always fails (policy `publishing.publish` is deny-by-default and says why).

## Flow (`production/release.py`)
1. `create(project, "1.0.0")` - plan with a 7-item checklist: version information, store page, marketing assets, pricing proposal,
   localization status, compliance review, QA sign-off.
2. `set_item` - `operate` for most items; **`qa_signoff` and `compliance_review` need `verify_results`** (a verified human).
3. `attach_build(plan, run)` - only a *succeeded* Unity build run **of the same project**.
4. `readiness(plan)` - lists every blocker: open checklist items, no build, any of the four gates not passed, completed tasks with
   unapproved deliverables.
5. `mark_candidate` - refused (and audited as denied) unless there are no blockers. Editing the checklist afterwards voids
   candidacy.
6. `request_release_approval` - files a `production_release` approval (risk critical, evidence attached). Decided in the Approval
   Center by a verified human with `approve_requests`; the requester/agents cannot decide it.
7. `clear_for_publish` - needs `approve_requests`, re-checks readiness, **consumes** the single-use approval and sets
   `approved_for_publish`. That status only records a human decision. Any real publishing happens manually, outside StudioOS.

Plans in `approved_for_publish` or `rejected` are frozen. The A-J pipeline's `j_rc_review` stage is additionally gated by an
`external_publish` approval.

## Not implemented
Steam build upload (SteamPipe), store page management, key distribution, pricing automation, localization tracking beyond a
checklist item, compliance content, post-release monitoring. These stay disabled until an approved design exists.
