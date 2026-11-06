# Quality Management (Phase 8)

Completion is not acceptance. A task can be `completed` while its deliverable is a draft; `unaccepted_completed_tasks` lists
those, the Director's monitor and the release readiness check both flag them.

## Deliverables (`production/deliverables.py`)
Types: research_report, game_design_document, technical_design_document, character_specification, worldbuilding_document,
asset_brief, code_proposal, qa_report, build_report, release_checklist, other. Fields: id, project, task, agent, type, title,
version, status (draft / in_review / revision / approved / rejected), review history, approved version.
* Versions are immutable rows (trigger); review history is append-only (trigger). Content hash recorded per version.
* Agents may create, add versions to, and submit drafts; **only a verified human with `review_tasks`** approves, requests revision
  (note required) or rejects. Not by agents, not by name strings.
* Approved content cannot be replaced silently: new versions are refused, the DB trigger blocks edits, and the only route is
  `request_revision_of_approved` (human, with reason) which keeps `approved_version` on record.
* A task can only be linked from the same project; titles are unique per project and type.

## Gates (`production/quality.py`)
Gates evaluate persisted evidence only; each returns a per-criterion result with the measured detail.
| Gate | Criteria |
|---|---|
| design_completeness | approved GDD exists; its approved content >= 200 characters |
| technical_design_review | approved technical design document exists |
| asset_validation | no imported/reviewed/approved asset without a verified file; no rejected assets; >= `min_approved` approved assets |
| code_review | no code proposal left in draft/in_review/revision |
| build_validation | latest Unity build run `succeeded` with 0 compiler errors |
| qa_acceptance | latest Unity test run succeeded with 0 failures and >= `min_tests`; approved QA report exists |
| release_readiness | design, technical, build and QA gates all `passed` |
Evaluation needs a verified human with `operate` or a system principal; **agents cannot evaluate**. Results are stored per
project (`quality_gates`) and audited (`quality.gate_passed|failed`). A gate with no evidence fails; it is never "pending-as-pass".

## QA evidence
QA evidence = Unity run rows (`unity_runs`, evidence-validated), ingested NUnit files (`unity_test_runs`) and approved `qa_report`
deliverables, linked to a project and optionally a task. Defect tracking beyond tasks/failed tasks is not implemented.

## Limits
Gate thresholds are fixed in code (parameters `min_approved`, `min_tests`); there is no UI to define custom gates. Content
quality (is the GDD *good*?) is a human judgement; gates only measure presence, state and size.
