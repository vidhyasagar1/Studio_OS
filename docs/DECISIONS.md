# Architecture Decisions

| # | Decision | Reason |
|---|---|---|
| 1 | Modular monolith, SQLite, no ORM | Single user/machine; minimal dependencies; explicit SQL is auditable |
| 2 | `src/studioos` layout instead of top-level packages | Avoids clashes with data folders (`agents/`, `memory/`); no install step needed (`pythonpath=src`) |
| 3 | Autocommit connection + explicit `transaction()` with savepoints and a lock | Atomic multi-step operations (consume approval + write), safe nesting, safe for Streamlit threads |
| 4 | Approvals single-use, category-specific, expiring, human-only | Prevents reuse/laundering of consent; satisfies "no agent may bypass governance" |
| 5 | Paid spend requires approved budget headroom AND an approval | Two independent controls |
| 6 | Execution lifecycle modelled as separate facts; `ai_executed` only via human attestation | No fake execution records; no unsupported Claude Code automation |
| 7 | External API provider exists but is permanently disabled in Phase 1 | Enterprise subscription does not imply API access; no cost exposure |
| 8 | Agents cannot complete/review their own work, write studio memory, or verify | Treat AI output as untrusted |
| 9 | Task statuses expanded to 11 per spec; `failed → pending` = retry | Spec compliance; retry is a workflow concern |
| 10 | Workflow `planning_only` default; `begin_stage` refused until mode is deliberately switched | Prevents accidental execution |
| 11 | Memory search uses `LIKE` (escaped), no FTS/vector DB | Spec: SQLite only in Phase 1 |
| 12 | Built-in `.env` loader instead of python-dotenv / pydantic-settings | Org policy forbids installing software; fewer dependencies |
| 13 | Unity integration is read-only inspection + DB records; successful build needs human + evidence file | Never claim a build that did not happen |
| 14 | Dashboard uses `st.navigation` (**superseded in part:** the typed "Acting as" name was removed - see #16; the belief that `st.navigation` alone avoids Streamlit's legacy page discovery was wrong - see #26) | Explicit page list |
| 15 | Agent definitions live at `agents/<id>/profile.yaml` + `instructions.md` | Long instruction text sits beside the definition |
| 16 | **Identity = signed `Principal` objects issued by `IdentityService`; name strings carry no authority** (replaces the Phase 1 denylist) | A denylist cannot define 'human'; authority must come from authentication, not a caller-supplied label |
| 17 | Operators with scrypt-hashed passphrases and four roles; authority read from the DB role at call time | Immediate effect of demotion/deactivation; no embedded permissions to tamper with |
| 18 | Plain-string actors stay valid only for non-governed edits and are audited as unverified | Keeps the API usable for attribution while governed paths fail closed |
| 19 | Approval gates changeable only via owner-level `set_approval_requirement`; DB triggers back this up | Closes the `update_task(approval_category=None)` bypass |
| 20 | Gate re-validated at the execution boundary; approvals revocable | Revocation must actually stop execution |
| 21 | Memory trust derived from the principal; `source_type`/`author` inputs removed | Trust must not be caller-asserted |
| 22 | Budget: allocations + append-only ledger; `paid` flag removed; scoped spend approvals; rejections recorded | No path to spend without budget, approval and an authorized human |
| 23 | Untrusted text never reaches `unsafe_allow_html`; one static CSS use, enforced by a test | Do not assume Streamlit sanitizes HTML |
| 24 | `FileAccessPolicy`: absolute paths inside configured roots; containment checked before existence | Confinement without an existence oracle |
| 25 | Process-isolated deterministic handlers for enforceable timeouts; thread handlers report `may_still_be_running` | Python threads cannot be killed; never claim a task stopped when it may not have |
| 26 | `dashboard/pages` renamed `dashboard/views` | Streamlit legacy page discovery crashes the app after any widget interaction |
| 27 | Coverage not measured: `pytest-cov` is not a dependency and installs are not permitted | Report only what is measured |
