# CLAUDE.md - working agreement for StudioOS

## What this repo is
StudioOS: a Python 3.13 modular monolith (SQLite, Pydantic, PyYAML, Streamlit, Pytest) that manages an AI-assisted
game studio. Package: `src/studioos/`. No Unity game code in the product (a disposable validation game lives only under `tests/live/unity_game_template`). Phase 1.1 = governance hardening (see `docs/SECURITY.md`).

## Commands (use the venv; Windows)
- Tests: `scripts\run_tests.bat` or `.venv\Scripts\python.exe -m pytest -q` (adds ~1-2 min; scrypt + Streamlit tests)
- Health: `scripts\health_check.bat` - Dashboard: `scripts\run_dashboard.bat`
- First run: `python -m studioos.studio.main operator-add <name>` (creates the first `owner`), with `PYTHONPATH=src`
- Ad-hoc scripts need `PYTHONPATH=src` (use `;` between several paths on Windows)

## Layout
`core/` config, database (transactions, backup), migrations, models, identity, fs_policy, permissions, health, logging ·
`agents/` schemas, registry, lifecycle, runtime, messaging, validation, base_agent, execution_adapter · `tasks/` ·
`workflows/` · `governance/` (approvals, budget ledger, audit, policy) · `memory/` (+ embeddings interface) · `providers/` ·
`production/` (deliverables, quality, release, recovery) · `governance/project_access.py` · `providers/activation.py` · `integrations/{unity (registry, csharp, runner),git,steam}` ·
`studio/` (orchestrator, scheduler, director, projects, insights, events, reports, CLI) ·
`dashboard/{components,views}`. SQL: `database/migrations/` (001-017). Per-area docs: `docs/AGENT_WORKFORCE.md` etc.
Agent definitions: `agents/<id>/profile.yaml` + `instructions.md` (repo root, data not code).
**Do not rename `dashboard/views` back to `pages`** (Streamlit legacy page discovery breaks the app).

## Security rules that must not be weakened (each has regression tests in `tests/security/`)
1. **Authority comes from a verified `Principal`, never from a name/role/trust string.** Governed operations call
   `identity.require_human(principal, Permission.X)`. Do not add `str` fallbacks, denylists, or "trusted" parameters.
2. Agent/system principals hold **no** operator permissions. Agents never approve, review, attest, verify, record
   spend, write studio memory, or change governance.
3. Approval gates are protected: change them only via `TaskManager.set_approval_requirement` (owner, audited). Gates are
   re-checked at the execution boundary. Never bypass an approval to "make a test pass".
4. Money: no bypass flags. Actual spend needs budget headroom + scoped single-use approval + reference + authorized
   human; rejected attempts are recorded; ledger/allocations are append-only. Use `usage_records` for non-money.
5. Memory trust is derived from the writing principal. Do not add a `trust`/`source_type` input.
6. Untrusted text (titles, names, approval subjects, memory, AI output) must be rendered with `md_escape` or `st.text`;
   `unsafe_allow_html` is allowed only for the static CSS constant (a test enforces this).
7. Path inputs go through `FileAccessPolicy`; Git goes through `GitInspector` (read-only allowlist, redaction).
8. Never record work as executed/verified unless it was. `ai_executed` is True only after a human attests it.
9. No secrets in code, logs, tests, docs or Git. Settings use `SecretStr`. `.env` is untracked. Test passphrases are
   throwaway values used only on temporary databases.
10. All writes go through `core.database.transaction()`. Schema change = new numbered migration (never edit applied ones;
    a table rebuild needs the `-- migration: foreign_keys=off` header and must pass `foreign_key_check`).
10a. Agents never trigger execution, change lifecycle state, approve, verify or write studio memory. Restricting moves
     (pause/disable) are open; restoring capability needs a verified human. Messages never change state.
10b. The scheduler stays sequential and bounded; the Studio Director stays rule-based and cannot approve or execute.
10c. Memory authority: `human_verified` entries are authoritative; never add a path that lets an agent/system change them.
10d. Policy is default-deny; new sensitive actions need an explicit rule in `PolicyManager`. Do not implement external API,
     data-transfer, communication or publishing features without an approved design: they are denied by policy on purpose.
10e. Unity: only registered projects inside approved roots; no `shell=True`; runs need explicit enablement, a valid project, a
     non-`planning_only` mode and a verified human; success needs evidence (exit code alone is never success).
10f. Task completion is not acceptance: approved deliverables are frozen, reviews/gates/release approvals are human-only, and
     nothing publishes (`ReleaseService.publish` is denied by policy). No unrestricted autonomy mode; `bounded_local` is owner-set.
10g. Project access: `ProjectAccess` (roles viewer/reviewer/operator/admin/owner) is checked in addition to global permissions; new projects
     are members-only (`ProjectService.create_project`); studio ownership administers membership but is not membership. User-supplied paths
     go through `PolicyManager.resolve_path` (a test forbids other `fs.resolve` callers). Never accept a name string as identity.
10g2. Task operations are authorized in `TaskManager._authorize` (members-only: verified principal + project role; agents only touch their own
     tasks). Pass `principal=` on reads; do not add string-actor fallbacks for members-only projects.
10h. Recovery never repeats work automatically: non-idempotent retries need explicit human confirmation; no background daemon. External
     providers (`anthropic`, `openai`) stay default-off and fail closed: no request leaves without the master switch, a key from the
     operator's own `.env`, a project grant, an OWNER-consumed activation (bounded calls and lifetime), budget headroom and the per-call gate
     in `providers/activation.py`. Base URLs are fixed to the official hosts (loopback only for the local model); never read other tools'
     credentials; prompts never go to audit/usage rows.
10i. Project authorization goes through `PolicyManager.authorize(key, actor, project_id)` (keys in `PROJECT_ACTIONS`, default deny). `principal=None` is
     an ANONYMOUS caller (legacy open projects only); in-process components use `service.for_component(name)`, never a "trusted" flag. Studio
     ownership administers membership only (`project.manage_members`), nothing else.
10j. Approvals: verified human requesters, no self-decisions while another approver exists, project-bound decisions need project review.
     Money: exact minor-unit arithmetic (`budget_manager.cents`), never floats or epsilons. The audit log is hash-chained: never write to it
     except through `AuditManager.log`, and never log secrets (redaction also applies by key name).
10k. A phase is not "done" until each denied operation has a regression test; generated docs (`PROJECT_PERMISSION_MATRIX.md`) must match the code
     (`tests/unit/test_phase9_docs.py`). Never import `studioos.dashboard.app` in scripts: it initializes the default database.
10l. Deletion goes through `studio/deletion.py` only (purge, or tombstone where append-only history references the record; owner/admin, typed confirmation,
     reason, one transaction, audited; the workspace reset needs the studio owner and a verified backup). Never `DELETE` project data elsewhere; see `docs/DELETION.md`.
11. Do not commit, push, or touch `main` without the founder's explicit instruction. No software installs.

## Conventions
Typed Python; Pydantic models in `core/models.py`; domain errors in `core/exceptions.py`; tests in `tests/unit`,
`tests/integration`, `tests/security`, `tests/acceptance`. When behavior or limits change, update `docs/SECURITY.md`,
`docs/PROJECT_STATUS.md` and `docs/HANDOVER.md` (an acceptance test checks tables/pages/env-var documentation).
