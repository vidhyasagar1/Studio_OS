# Studio Memory

## Scopes
* **Studio** - shared institutional knowledge. Categories: `principle, policy, standard, decision`.
* **Project** - private to one project: `game_design, character, quest, worldbuilding, technical_decision, production_record`.
* **Agent** - private to one agent: `task_summary, execution_summary, lesson, known_limitation`.
Agent memory is context for that agent only; it never overrides studio or project knowledge.

## Entry
`id`, scope, `project_id`/`agent_id`, category, `key` (unique per space+category), `title`, `content`, `tags`, `version`,
`verification_status`, legacy `trust` (derived), provenance (`principal`, `principal_type`, `verified`, `source_ref`, time),
`related_tasks`, `related_deliverables` (references), `review_after`, `expires_at`, `superseded_by`, timestamps. Every
version is stored in `memory_versions` (append-only).

## Verification statuses
`unverified -> agent_generated / human_reviewed -> human_verified -> superseded`. **Status is derived from the verified
writer; no caller can supply it.**

| Writer | Allowed writes | Starts as |
|---|---|---|
| human (owner/approver) | studio, project, agent | `human_reviewed` |
| human (operator) | project, agent | `human_reviewed` |
| agent | project; its own agent memory (never studio) | `agent_generated` |
| system | project, agent | `unverified` |

* `review` (human, `operate`): agent_generated/unverified -> human_reviewed.
* `verify` (human, `verify_memory`): -> **human_verified** (authoritative). Only approvers/owners.
* `supersede` (human, `verify_memory`): marks an entry replaced by another in the same space; it becomes read-only.
* **Authoritative entries are protected:** agents and the system cannot change a `human_verified` entry; a human needs
  `verify_memory`, and the edit drops it back to `human_reviewed` (so it must be re-verified, and the change is logged);
  raw SQL cannot rewrite verified or superseded content (triggers).
* Every status change is in `memory_verification_events` (append-only) and the audit log (`memory.provenance_changed`).
* Updates need the version you read (`ConflictError` otherwise).

## Retrieval
One path: `retrieve(project_id, agent_id, scope, category, keyword, task_id, min_verification, statuses, trust_level, version,
include_studio, include_superseded, include_expired, recent_first, limit)`. **Visibility is studio (optional) + the given
project and/or agent only**, so another project's memory is never returned, including for keyword matches. Keyword search
uses SQLite FTS5 (`memory_fts`, kept in sync by triggers): input is reduced to quoted prefix tokens ANDed together, so
operators and SQL cannot be injected; results rank by bm25, otherwise by recency. `search()` is the older convenience
wrapper. `get(entry_id, project_id=...)` hides other projects' ids.

## Conflicts
On create/update, entries in the same space with the same title (case-insensitive) but different content open a persisted
`memory_conflicts` row (deduplicated, audited). `conflict_report()` gives a structured, side-by-side report (status, trust,
author, excerpts) with a recommendation; `resolve_conflict` (human, `verify_memory`) keeps one side and supersedes the other;
`dismiss_conflict` needs a reason. **Nothing is overwritten or deleted.** (`find_conflicts` is the older on-demand heuristic.)

## Review and expiry
`review_after` and `expires_at` are optional ISO dates. `due_for_review()` lists entries past their review date; expired
entries are excluded from `retrieve` unless `include_expired=True`. Nothing is deleted automatically.

## Semantic retrieval
`EmbeddingProvider` is an interface only; `semantic_search` raises `ProviderDisabled` ("no embedding provider"). No vector
database is used or required.

## Limits
Cross-project access is simply denied (there is no grant mechanism). `related_deliverables` are free-text references.
FTS matches word prefixes, not arbitrary substrings. Raw SQL can still set `verification_status` directly (there is no
database-level check of *who* verified); `human_verified` is protected from *rewrites*, not from being *assigned* by someone
with file access. The dashboard shows the status and offers verify, but has no UI for supersede, conflicts, review dates or
FTS filters.
