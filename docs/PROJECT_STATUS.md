# Project Status

Updated: 2026-11-06 - Branch `develop` - Phase 1.1 (governance hardening). Nothing is committed or pushed.

## Test result (measured)
`pytest -q` (full suite, ~2m15s): **336 passed, 1 skipped, 0 failed, 0 errors.**

| Directory | Passed |
|---|---|
| `tests/unit` | 86 |
| `tests/integration` | 51 |
| `tests/security` (new) | 186 |
| `tests/acceptance` | 13 |

The 1 skip is the symlink-escape test, which needs a privilege this machine does not grant; an NTFS **junction**
escape test (same reparse-point class) ran and passed.
**Coverage: not measured.** `pytest-cov`/`coverage` are not installed and installs are not permitted; `pyproject.toml`
carries an inert `[tool.coverage]` block for local use (`pip install pytest-cov`, then `pytest --cov=studioos`).

The Phase 1 suite had 145 tests. They were **migrated** to the principal-based API (a plain name string no longer
authorizes anything), keeping their scenarios; the only behavior tests that were *replaced* rather than adapted are the
old budget tests that exercised the removed `paid=False` flag (superseded by `tests/security/test_budget_controls.py`).

## Phase 1.1 acceptance criteria
| # | Criterion | Status | Evidence |
|---|---|---|---|
| 1 | Unverified actors cannot approve decisions | Done | `test_identity.py`, `test_governance.py` |
| 2 | Agents cannot impersonate humans | Done (within the in-process trust limit, SECURITY s7) | forged/edited principals fail signature checks |
| 3 | Approval requirements cannot be silently removed | Done | `test_gate_bypass.py` (service + DB triggers) |
| 4 | Agents cannot elevate memory trust | Done | `test_memory.py` |
| 5 | Actual expenditure cannot bypass governance | Done | `test_budget_controls.py` |
| 6 | Untrusted dashboard text cannot execute injected HTML | Done as tested via AppTest; **not browser-verified** | `test_html_injection.py` |
| 7 | Dashboard file access restricted | Done | `test_filesystem.py` |
| 8 | Git credentials not exposed in logs | Done | `test_git_redaction.py` |
| 9 | Timeout limitations documented or addressed | Documented + process isolation available | `test_timeouts.py` |
| 10 | Regression tests reproduce/prevent original vulnerabilities | Done | `tests/security/` |
| 11 | Documentation reflects actual enforcement | Done; checked by acceptance tests | `SECURITY.md`, `.env.example` test |
| 12 | Existing functionality still passes | Done (migrated suite green) | full run above |

## Verified by actually running
- Full test suite (above), including headless Streamlit sign-in and page-interaction tests.
- `scripts\setup.bat` and `scripts\health_check.bat` against a temporary database: migrated to schema 6, health OK.
- Phase 1 -> 1.1 upgrade path: a schema-5 database with data upgrades to 6 without loss (`test_identity.py`).

## Known limitations and remaining risks (see `SECURITY.md` section 7 for detail)
1. **In-process trust boundary**: code in the same process can read the signing key, issue agent principals, or call
   `approvals.consume()`. Agents are configuration, not sandboxed.
2. **Local passphrase authentication only**: no MFA/SSO; sessions end on restart; CLI automation passphrases live in the
   process environment.
3. **Dashboard has no TLS/network hardening** - localhost only. `viewer` read-only is enforced in the dashboard layer;
   non-governed edits accept unverified string actors (recorded as unverified).
4. **SQLite protections are tamper-resistant, not tamper-proof**; database and backups unencrypted.
5. **Money stored as REAL** (2-decimal validated); revoking a consumed spend approval does not reverse ledger entries.
6. **Thread-based timeouts cannot stop a handler** (reported honestly); only process-isolated handlers are killable, and
   a killed handler may leave partial side effects.
7. Reserved-name blocking and log redaction are heuristic; Markdown escaping verified in AppTest, not in a real browser.
8. Direct `git push` cannot be stopped by the application: enable GitHub branch protection on `main`.
9. The real dev database `data/studioos.db` (git-ignored) is still schema 5; it migrates to 6 on next start. No operators
   exist yet: create the first owner with `operator-add` before using governed features.
10. Unity integration still tested only against synthetic projects; no real Unity project/build has been exercised.
11. Leftover empty prototype folders (`config db models registry approvals budget workflow director`) remain in
    `src/studioos/` (only `__pycache__`, git-ignored); delete manually. Pre-existing `check.bat`/`requirement.bat`
    are untouched. No Git commit was made.

## Found and fixed during this phase (beyond the audit list)
- The path policy was a file-existence oracle for the whole disk -> containment is now checked before existence.
- Streamlit legacy `pages/` discovery crashed the app after any widget interaction -> package renamed `views`.
- Reserved-name matching missed `claude-code`/`agent_007` -> word-based matching.
- Execution adapter looked up records before authorizing -> authorize first.
- SSH remotes were mangled by generic e-mail redaction -> secrets-only redactor for Git output.

## Blockers
None. No permission request was refused.

## Next implementation action
Review and commit this work, enable GitHub branch protection on `main`, create the first owner operator, then
Phase 2 item 1/2: OS-level/SSO identity and process-separated agent execution (closes limitation 1), or a real Unity loop.
