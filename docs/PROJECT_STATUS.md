# Project Status

Branch `develop`; the work packages WP1-WP12 of the final completion campaign are committed and pushed (WP13-WP15 are the closing test,
documentation and verification steps). **Authoritative, per-feature status with its evidence: `FINAL_IMPLEMENTATION_REPORT.md`.** Security:
`SECURITY_MODEL.md`, `SECURITY.md`, `SECURITY_REVIEW.md`. Operations: `INSTALLATION.md`, `OPERATIONAL_RUNBOOK.md`. Tests: `TESTING.md`.

## Test result (measured)
Default run after the last source change of WP12: **1,039 passed, 15 skipped, 0 failed** (1,054 collected). Skips: 9 opt-in browser tests,
2 symlink tests (privilege), 3 live provider tests (paid, need keys), 1 real-Unity test (opt-in). Browser suite (real Chrome): 9 passed.
Real-Unity validation on a disposable game: 17 of 17 steps. **Coverage is not measured.** The last full regression after the final
change is recorded in `FINAL_IMPLEMENTATION_REPORT.md`.

## Feature status (labels: Implemented and tested / Implemented but untested / Partially implemented / Mocked / Interface only / Not implemented / Blocked)
| Area | Status |
|---|---|
| Platform, agents, tasks, workflows, scheduler (sequential, bounded), memory, approvals, budget, audit | Implemented and tested |
| Central authorization (26 domain rules, 29 project actions, 20 studio actions; generated inventory; denial test per key) | Implemented and tested |
| Audit integrity (hash chain, boundary, HMAC checkpoints, anchors) | Implemented and tested (limits in `SECURITY_MODEL.md` section 9) |
| Legacy project transition (impact report, recommendations, dry run, audit) | Implemented and tested |
| Money as integer minor units with per-currency precision | Implemented and tested |
| Encrypted backup, verified restore, retention | Implemented and tested (Windows DPAPI only; user-profile-bound) |
| AI provider clients (Anthropic, OpenAI, local model) with owner activation and per-call gate | Mocked: tested against a local mock server; **never run against the real services** |
| Studio Director: structured objectives, human-approved plans, outcome-based branching, checkpoints | Implemented and tested |
| AI-assisted planning | Mocked: scripted providers only; a real model's plan quality is untested |
| Dashboard (14 pages, role matrix over every page, browser-verified) | Implemented and tested |
| Unity: registry, inspection, bounded runner, tests, build, artifact and smoke verification | Implemented and tested on real Unity 2022.3.28f1 with a **disposable game**; one patch version, Windows Mono only |
| Windows installation and operations (setup, start/stop/status, backup, restore) | Implemented and tested (the `pip install` branch and PowerShell execution were not run) |
| Performance and reliability (regex DoS, thread safety, race, hard kill) | Implemented and tested on one machine with small data |
| Fully autonomous AI studio / unattended agents | Not implemented by design; real providers untested |
| Publishing, Steam upload, payments, external communication | Not implemented (denied by policy) |
| Memory embeddings | Interface only |
| Encryption at rest of the live database, TLS / remote access | Not implemented (localhost only) |
| First live AI request, IL2CPP / other platforms, content-rich game | Blocked or untested: no credentials, one platform, small game |

Schema version 20, 56 tables, 88 triggers, 14 agents.

## Known limitations and remaining risks
See `SECURITY_MODEL.md` section 11 (in-process trust, unencrypted live database, legacy open projects, audit tail after the newest
checkpoint, provider clients unproven against real services, Unity scope, performance scope). Also: direct `git push` cannot be stopped by
the application (enable GitHub branch protection on `main`); the development database `data/studioos.db` (git-ignored) holds no operators or projects.

## Blockers
None for the delivered scope. Inputs needed for further steps: an API key and written authorization for the first live provider run, an approved
cryptography library for portable backups, a real game project for deeper Unity validation.
