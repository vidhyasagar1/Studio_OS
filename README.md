# StudioOS

A modular operating system for an AI-assisted indie game studio (Unity 2022.3 LTS, RPG/adventure, PC/Steam).

**Phases 1-8** add a ten-page dashboard, Unity integration (registry, inspection, a bounded build/test runner that is
disabled by default), versioned deliverables, quality gates, release preparation and a 35-stage RPG pipeline.
Core platform (Phases 1-5) = management platform + governance: an agent workforce (definitions, lifecycle, runtime, messaging), tasks and
workflows with a safe scheduler and a rule-based Studio Director, governance (verified-human approvals, budget ledger,
policy, audit), studio memory with verification and full-text retrieval, Unity/Git/Steam foundations, and a Streamlit dashboard.
It does **not** run autonomous agents, call paid AI APIs, or contain a game. Claude Code (interactive, human-run) is the
execution environment; every result records who really produced it.

## Quick start (Windows 11)

```bat
scripts\setup.bat            :: creates .venv only if missing; installs only if packages are missing
set PYTHONPATH=src
.venv\Scripts\python.exe -m studioos.studio.main operator-add YourName    :: first operator = owner (prompts for a passphrase)
scripts\health_check.bat     :: exit 0 = healthy
scripts\run_dashboard.bat    :: http://localhost:8501  -> sign in with the operator name + passphrase
scripts\run_tests.bat        :: automated tests (about 1-2 minutes)
```

Git Bash: `scripts/run_dashboard.sh`. CLI commands: `init health backup status agents workflows report operators
operator-add seed-demo unity-check` (`python -m studioos.studio.main <command>`).

You must sign in to change anything that is governed (approvals, reviews, budgets, memory trust, expenditure, gates).
A name typed into a form carries no authority. Configuration: copy `.env.example` to `.env` (gitignored); it lists every
supported `STUDIOOS_*` variable. No API key is needed or used.

## Documentation
`docs/PHASE_STATUS.md` (**what is and is not done**) · `docs/OPERATIONS.md` · `docs/DASHBOARD.md` ·
`docs/UNITY_INTEGRATION.md` · `docs/PRODUCTION_PIPELINE.md` · `docs/AUTONOMOUS_STUDIO.md` ·
`docs/QUALITY_MANAGEMENT.md` · `docs/RELEASE_MANAGEMENT.md` · `docs/FINAL_SYSTEM_ARCHITECTURE.md` ·
`docs/IMPLEMENTATION_REPORT_PROMPT_2.md` · `docs/USER_GUIDE.md` · `docs/ARCHITECTURE.md` · `docs/SECURITY.md` and
`docs/SECURITY_REVIEW.md` · `docs/AGENT_WORKFORCE.md` · `docs/TASK_MANAGEMENT.md` · `docs/WORKFLOW_ENGINE.md` ·
`docs/GOVERNANCE.md` · `docs/BUDGET_MANAGEMENT.md` · `docs/STUDIO_MEMORY.md` · `docs/DATABASE.md` · `docs/TESTING.md` ·
`docs/NEXT_SESSION_HANDOVER.md` · `docs/IMPLEMENTATION_REPORT_PROMPT_1.md` · `docs/ROADMAP.md` · `docs/DECISIONS.md` ·
`docs/CHANGELOG.md` · `CLAUDE.md`
- `docs/SECURITY_MODEL.md` - what the code enforces and what it does not (Phase 9); `docs/PROJECT_PERMISSION_MATRIX.md` - roles and policy actions
- `docs/OPERATIONAL_RUNBOOK.md` - start, health, backups, upgrades, operator administration, incidents, Unity validation
- `docs/PHASE_9_INITIAL_AUDIT.md`, `docs/PHASE_9_IMPLEMENTATION_REPORT.md` - Phase 9 audit and results
