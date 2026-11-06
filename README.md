# StudioOS

A modular operating system for an AI-assisted indie game studio (Unity 2022.3 LTS, RPG/adventure, PC/Steam).

**Phase 1.1** = management platform + governance hardening: agent definitions, tasks, workflows, governance
(verified-human approvals, budget ledger, audit), memory, Unity/Git/Steam foundations, and a Streamlit dashboard.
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
`docs/USER_GUIDE.md` (operating it) · `docs/SECURITY.md` (identity model, controls, **limits**) · `docs/ARCHITECTURE.md` ·
`docs/PROJECT_STATUS.md` (what is and is not done) · `docs/ROADMAP.md` · `docs/DECISIONS.md` · `docs/CHANGELOG.md` ·
`docs/HANDOVER.md` · `CLAUDE.md`
