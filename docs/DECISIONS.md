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
| 28 | Agent lifecycle: restricting moves open to anyone, restoring moves need a verified human, runtime moves need a system principal | Fail-safe direction is always allowed; capability can only be granted by authority |
| 29 | Task states unchanged (11); WAITING_APPROVAL derived, ARCHIVED a soft flag | Do not add conflicting states; keep history intact |
| 30 | Conditional workflow stages are evaluated at initialization (`run_if`), not as runtime outcome branching | Deterministic, auditable plans; runtime branching deferred |
| 31 | Scheduler and director stay sequential/rule-based | Predictability and honesty: no AI claims, no uncontrolled concurrency |
| 32 | Approvals immutable and decisions final (triggers); budget revisions need an approved `budget_change`; owner threshold for large spend | Prevents silent rewriting of consent and unreviewed large commitments |
| 33 | Reservations model approved commitments separately from proposals and actuals | Distinguish proposed cost / approved commitment / reserved / actual |
| 34 | Policy engine is default-deny; some rules evaluate-only for now | Centralize incrementally without destabilizing working service checks (gap recorded) |
| 35 | Memory statuses replace the 3-value trust as the authority model; `trust` stays as a derived legacy field | Spec needs five levels; avoids breaking existing readers |
| 36 | FTS5 for keyword retrieval, quoted-token queries only; embeddings are an interface | No vector DB; no query-language injection |
| 37 | FK-off migration mode with a `foreign_key_check` gate | Needed to rebuild tables SQLite cannot ALTER, without risking silent corruption |
| 38 | Execution mode is per project; default `supervised` (Phase 1-5 behaviour); widening needs an owner; no unrestricted mode | Keeps existing behaviour while making autonomy explicit and bounded |
| 39 | Unity runs use `-buildWindows64Player` / `-runTests`, not `-executeMethod` | No script has to be written into the Unity project; the project is never modified |
| 40 | A Unity run succeeds only with exit code AND log AND output/results AND no compiler errors | Exit code alone is not evidence |
| 41 | Deliverable versions immutable; approved content frozen at service and trigger level; reviews human-only | Task completion is not acceptance; no silent replacement |
| 42 | `ReleaseService.publish` always denied; `approved_for_publish` only records a human approval | StudioOS never publishes or touches accounts |
| 43 | Quality gates are computed from stored evidence by humans/system, never agents | Gates must be measurable and not self-attested |
| 44 | C# inspection stays regex-based and labelled `basic_regex_not_semantic` | No compiler/Roslyn dependency; no claim of semantic analysis |
| 45 | Dashboard pages call services; aggregation lives in `studio/insights.py` | No business rules in Streamlit pages |
| 46 | Per-project membership with `open` legacy mode; new projects are `members` | Denied-by-default for new work without breaking existing data/tests; open projects are visible and warned |
| 47 | Studio owner administers membership but has no implicit project rights | Studio administration must stay separate from project access |
| 48 | One door for user-supplied paths (`PolicyManager.resolve_path`), guarded by an inventory test | A policy decision must precede every path resolution |
| 49 | Provider activation gate that always refuses while no client exists | Approvals alone must never enable an unimplemented external feature |
| 50 | Real-browser tests are opt-in and skipped by default | They need an installed browser and ~90s; reports must say when they did not run |
| 51 | Real provider clients (Anthropic, OpenAI, local) ship disabled; each project needs an owner-consumed activation (bounded calls and lifetime) and every call is gated and audited | Real capability without any unattended, unbounded or unaudited spend or data transfer |
