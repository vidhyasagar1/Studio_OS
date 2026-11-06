# Project Status

Updated: 2026-11-06 - Branch `develop` - Phases 1-8 implemented. **Nothing from Phases 2-8 is committed or pushed.**
Authoritative phase detail: `PHASE_STATUS.md`. Security detail: `SECURITY.md`, `SECURITY_REVIEW.md`.

## Test result (measured)
`pytest -q` (full suite, 4m43s): **674 passed, 10 skipped (8 opt-in browser tests + 2 symlink); browser suite 8 passed, 0 failed, 0 errors.**

| Directory | Tests |
|---|---|
| `tests/unit` | 232 |
| `tests/integration` | 76 |
| `tests/security` | 206 |
| `tests/acceptance` | 13 |

The 1 skip is the symlink-escape test (needs a privilege this machine does not grant); an NTFS junction escape test ran and
passed. **Coverage: not measured** (`pytest-cov` not installed; installs are not permitted).

## Phase status
| Phase | Status |
|---|---|
| 1 / 1.1 Platform and governance hardening | COMPLETE (committed `d450711`, pushed to `origin/develop`) |
| 2 AI Workforce | COMPLETE (uncommitted) |
| 3 Task and Workflow Orchestration | PARTIALLY COMPLETE (uncommitted) |
| 4 Studio Governance | PARTIALLY COMPLETE (uncommitted) |
| 5 Studio Memory | COMPLETE (uncommitted) |
| 6 Streamlit Dashboard | PARTIALLY COMPLETE (uncommitted; not browser-verified) |
| 7 Unity Integration | PARTIALLY COMPLETE (uncommitted; synthetic projects only) |
| 8 Autonomous Studio | PARTIALLY COMPLETE (uncommitted; rule-based Director, no real AI) |

Schema version 12, 47 tables, 14 agents. Gaps and evidence per criterion: `PHASE_STATUS.md`.

## Verified by actually running
- Full test suite (above), including migration upgrade tests on populated older databases (data, FKs, triggers, rollback).
- Phase 1.1 security regression suites unchanged and passing.

## Known limitations and remaining risks
1. In-process trust boundary (code in the same process can reach the signing key); agents are configuration, not sandboxed.
2. Local passphrase authentication only; no MFA/SSO. Dashboard is localhost only, no TLS.
3. SQLite protections are tamper-resistant, not tamper-proof; database and backups are unencrypted.
4. Thread handlers cannot be killed (reported honestly); process-isolated handlers can.
5. Policy engine is not yet the single enforcement point (some rules evaluate-only).
6. `human_verified` memory is protected from rewrites but can be assigned by raw SQL.
7. No real AI provider exists; no external API, publishing or communication feature exists (denied by policy).
8. No dashboard UI for scheduler, director, messaging, reservations, category limits, memory conflicts.
9. The real dev database `data/studioos.db` (git-ignored) is an older schema and migrates to 10 on next start; create the
   first owner with `operator-add` if none exists.
10. Direct `git push` cannot be stopped by the application: enable GitHub branch protection on `main`.
11. Unity integration is only tested against synthetic projects.

## Blockers
None.

## Next implementation action
Review and commit Phases 2-5, then close the Phase 3/4 gaps and add front ends (see `NEXT_SESSION_HANDOVER.md`).
