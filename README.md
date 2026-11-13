# StudioOS

A modular operating system for an AI-assisted indie game studio (Unity 2022.3 LTS, RPG/adventure, PC/Steam).

**Phases 1-8** add a dashboard (14 pages), Unity integration (registry, inspection, a bounded build/test runner that is
disabled by default), versioned deliverables, quality gates, release preparation and a 35-stage RPG pipeline.
Core platform (Phases 1-5) = management platform + governance: an agent workforce (definitions, lifecycle, runtime, messaging), tasks and
workflows with a safe scheduler and a rule-based Studio Director, governance (verified-human approvals, budget ledger,
policy, audit), studio memory with verification and full-text retrieval, Unity/Git/Steam foundations, and a Streamlit dashboard.
It does **not** run unattended autonomous agents, make payments, publish anything, or contain a game of its own. Real AI provider clients
(Anthropic, OpenAI, a local model) exist but are **off by default, mock-tested only and gated per project** (see `docs/AI_PROVIDER_SETUP.md`);
Claude Code (interactive, human-run) remains the default execution environment, and every result records who really produced it.
Status of every feature, with its evidence, is in `docs/FINAL_IMPLEMENTATION_REPORT.md`.

## Quick start (Windows 11)

```bat
scripts\setup.bat            :: creates .venv only if missing; installs only if packages are missing
set PYTHONPATH=src
.venv\Scripts\python.exe -m studioos.studio.main operator-add YourName    :: first operator = owner (prompts for a passphrase)
scripts\health_check.bat     :: exit 0 = healthy
scripts\start.bat            :: dashboard in the background, http://localhost:8501 -> sign in; scripts\status.bat, scripts\stop.bat
scripts\backup.bat           :: encrypted backup; scripts\restore.bat <id> restores (see docs/BACKUP_RESTORE.md)
scripts\run_tests.bat        :: automated tests (about 12 minutes)
```

Git Bash: `scripts/run_dashboard.sh`. CLI commands: `init health backup status agents workflows report operators
operator-add seed-demo unity-check backup backup-list backup-verify restore backup-prune dashboard-start dashboard-stop dashboard-status` (`python -m studioos.studio.main <command>`). Installation and every script: `docs/INSTALLATION.md`.

You must sign in to see **anything**: until then the dashboard shows only the sign-in form, on every URL. Governed changes
(approvals, reviews, budgets, memory trust, expenditure, gates) also need the matching role. A name typed into a form carries no authority. Configuration: copy `.env.example` to `.env` (gitignored); it lists every
supported `STUDIOOS_*` variable. No API key is needed unless you choose to enable an AI provider.

## Documentation
`docs/PHASE_STATUS.md` (**what is and is not done**) · `docs/OPERATIONS.md` · `docs/DASHBOARD.md` ·
`docs/UNITY_INTEGRATION.md` · `docs/PRODUCTION_PIPELINE.md` · `docs/AUTONOMOUS_STUDIO.md` ·
`docs/QUALITY_MANAGEMENT.md` · `docs/RELEASE_MANAGEMENT.md` · `docs/FINAL_SYSTEM_ARCHITECTURE.md` ·
`docs/IMPLEMENTATION_REPORT_PROMPT_2.md` · `docs/USER_GUIDE.md` · `docs/ARCHITECTURE.md` · `docs/SECURITY.md` and
`docs/SECURITY_REVIEW.md` · `docs/AGENT_WORKFORCE.md` · `docs/TASK_MANAGEMENT.md` · `docs/WORKFLOW_ENGINE.md` ·
`docs/GOVERNANCE.md` · `docs/BUDGET_MANAGEMENT.md` · `docs/STUDIO_MEMORY.md` · `docs/DATABASE.md` · `docs/TESTING.md` ·
`docs/NEXT_SESSION_HANDOVER.md` · `docs/IMPLEMENTATION_REPORT_PROMPT_1.md` · `docs/ROADMAP.md` · `docs/DECISIONS.md` ·
`docs/CHANGELOG.md` · `CLAUDE.md`
- `docs/DEVELOPER_GUIDE.md` - setup, architecture, the read-authorisation rule, tests · `docs/TROUBLESHOOTING.md` - symptoms and fixes
- `docs/SECURITY_MODEL.md` - what the code enforces and what it does not (Phase 9); `docs/PROJECT_PERMISSION_MATRIX.md` - roles and policy actions
- `docs/OPERATIONAL_RUNBOOK.md` - start, health, backups, upgrades, operator administration, incidents, Unity validation
- `docs/PHASE_9_INITIAL_AUDIT.md`, `docs/PHASE_9_IMPLEMENTATION_REPORT.md` - Phase 9 audit and results
- `docs/INSTALLATION.md` - Windows installation and the script reference · `docs/BACKUP_RESTORE.md` · `docs/AI_PROVIDER_SETUP.md` · `docs/PERFORMANCE.md` · `docs/FINAL_IMPLEMENTATION_REPORT.md` - final status of every work package
