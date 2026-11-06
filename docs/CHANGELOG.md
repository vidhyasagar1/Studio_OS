# Changelog

## 0.1.1 - 2026-11-06 (Phase 1.1 governance hardening, uncommitted on `develop`)
- **Identity:** `IdentityService` (operators, scrypt, lockout, signed principals, roles); all human-only operations now
  require a verified principal. Migration `006_hardening.sql`.
- **Approval gates:** removed `approval_category` from `update_task`; owner-only audited `set_approval_requirement`;
  boundary re-check; approval revocation; DB triggers.
- **Memory:** trust derived from the principal; `verify` needs `verify_memory`; immutable version history.
- **Finance:** removed `paid=False`; allocations, scoped spend approvals, append-only ledger, rejection records, usage records.
- **Dashboard:** no untrusted `unsafe_allow_html`; sign-in; package renamed `views`; revoke/gate/budget UI.
- **Files/Git/timeouts:** `FileAccessPolicy`; Git credential redaction; process-isolated handlers; honest timeout reporting.
- Also fixed: path-policy existence oracle; reserved-name matching; authorize-before-lookup in the execution adapter;
  Streamlit legacy-pages crash after widget interaction.
- Docs, `.env.example`, tests (see PROJECT_STATUS for counts).

## 0.1.0 - 2026-11-06 (Phase 1, uncommitted on `develop`)
- M0/M1 Core: settings, JSON logging with redaction, SQLite with transactions, versioned migrations (5), health checks, backup, CLI.
- M2 Workforce: 14 validated agent definitions (YAML + instructions), registry, permission validation, base agent, execution adapter.
- M3 Tasks: 11-state machine, dependencies with cycle detection, history, search/filter, validation, destructive-delete gate.
- M4 Workflows: `RPG_GAME_PRODUCTION` (13 stages), runs with retry/recovery/pause/resume/cancel, planning-only mode, event history.
- M5 Governance: approvals (human-only, expiring, single-use), budget, append-only audit, git/policy classification.
- M6 Memory: studio/project/agent scopes, versions, provenance, isolation, conflicts, verification.
- M7 Dashboard: 10 dark-themed pages on real data; demo data labelled.
- M8 Tests + docs + Windows scripts; provider architecture; Unity/Git/Steam foundations.
- Replaced the earlier prototype layout (initial scaffold of this session) with the structure described in ARCHITECTURE.md.
