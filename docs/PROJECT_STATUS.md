# Project Status

Updated: 2026-11-06 - Branch `develop` - Phases 1-9 implemented, committed and pushed to `origin/develop` (Phase 9 in verified increments).
Authoritative phase detail: `PHASE_STATUS.md`. Security: `SECURITY_MODEL.md`, `SECURITY.md`, `SECURITY_REVIEW.md`. Operations: `OPERATIONAL_RUNBOOK.md`.

## Test result (measured)
`pytest -q` (full suite, 8m24s): **806 passed, 11 skipped (9 opt-in browser tests + 2 symlink); browser suite 9 passed, 0 failed, 0 errors.**

| Directory | Tests (collected) |
|---|---|
| `tests/unit` | 321 |
| `tests/integration` | 127 |
| `tests/security` | 347 |
| `tests/acceptance` | 13 |
| `tests/browser` (opt-in) | 9 |

Skips: the 9 real-browser tests are opt-in (`STUDIOOS_BROWSER_TESTS=1`) and the 2 symlink-escape tests need a privilege this machine does
not grant (NTFS junction variants ran). **Coverage: not measured** (`pytest-cov` is not installed; installs are not permitted).

## Phase status
| Phase | Status |
|---|---|
| 1 / 1.1 Platform and governance hardening | COMPLETE |
| 2 AI Workforce | COMPLETE |
| 3 Task and Workflow Orchestration | PARTIALLY COMPLETE (no outcome-based branching, concurrency or AI Director) |
| 4 Studio Governance | PARTIALLY COMPLETE (25 project actions + 26 rules are central; agent lifecycle, attestation, operator/settings administration are service-local) |
| 5 Studio Memory | COMPLETE (project-isolated since Phase 9) |
| 6 Streamlit Dashboard | PARTIALLY COMPLETE (14 pages incl. Security and Access, Governance Overview, System Health; real-browser verified in Chrome; no UI for budget reservations/limits creation) |
| 7 Unity Integration | PARTIALLY COMPLETE (validated with a real Unity 2022.3.28f1 on a **minimal probe project** only; see `UNITY_INTEGRATION.md`) |
| 8 Autonomous Studio | PARTIALLY COMPLETE (rule-based Director, no real AI) |
| 9 Security, governance and operational readiness | PARTIALLY COMPLETE (see `PHASE_9_IMPLEMENTATION_REPORT.md`; remaining items listed below) |

Schema version 19, 54 tables, 79 triggers, 14 agents.

## Verified by actually running
- Full suite (above) and the real-browser suite; populated schema-5 and schema-6 databases upgrade to 16 with data preserved.
- Real Unity 2022.3.28f1: open/inspect/build/error classification on a probe project (not a game).
- Database health on temporary databases: integrity ok, 0 foreign-key violations, audit hash chain verified.

## Known limitations and remaining risks
1. In-process trust boundary; agents are configuration, not sandboxed. Local passphrase authentication only; no TLS (dashboard is localhost only).
2. The live SQLite database is unencrypted (backups are DPAPI-encrypted and user-profile-bound); the audit hash chain detects edits/deletes/injection but not truncation of the newest rows, and pre-013 rows are unchained.
3. Legacy `open` projects keep global-permission-only access (and accept plain-string actors) until an administrator transitions them.
4. Central enforcement is not 100%: agent lifecycle, attestation/verification, operator/settings administration, workflow-definition registration.
5. Money is exact in arithmetic but stored in `REAL` columns (guarded by triggers); no payment processing exists.
6. Real provider clients exist (Anthropic, OpenAI, local model) and are tested against a local mock server only: no live request has ever been made (no keys exist here). They are off by default and gated per project (see `AI_PROVIDER_SETUP.md`). No publishing or communication feature exists.
7. Unity: real validation covered a minimal probe project; real game projects, packages, the Test Framework and other platforms are unverified.
8. Direct `git push` cannot be stopped by the application: enable GitHub branch protection on `main`.
9. The development database `data/studioos.db` (git-ignored) was initialized by tooling and holds no operators or projects; create the first owner with `operator-add`.

## Blockers
None. (A real game project and an authorized AI provider client are inputs for Phase 10, not blockers for this phase.)

## Next implementation action
See `PHASE_9_IMPLEMENTATION_REPORT.md` section 19 and `NEXT_SESSION_HANDOVER.md`.
