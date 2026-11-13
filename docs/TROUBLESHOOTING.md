# Troubleshooting

| Symptom | Cause | What to do |
|---|---|---|
| The dashboard shows only "Sign in with your operator name and passphrase" | By design: nothing renders until you are signed in. A browser refresh or a new tab is a new session | Sign in from the sidebar. Create the first operator with `python -m studioos.studio.main operator-add <name>` (`PYTHONPATH=src`) |
| Signed in, but a project is missing | Projects are members-only; you see only projects you are a member of (studio ownership administers membership but is not membership) | Ask a project owner/admin to add you (Projects -> Members). Legacy open projects: Security and Access -> make members-only |
| "policy denied ... is not a member of project N" | You hold the global role but not a role in that project | Same as above |
| A button does nothing / is missing | Your role lacks the capability (viewer is read-only; approvals and budgets need the matching global permission **and** a project role) | The page states the missing role; see `docs/PROJECT_PERMISSION_MATRIX.md` |
| "policy denied budget.change: revising an approved budget needs an approved budget_change" | A budget is already approved; changing it needs a scoped approval | File a `budget_change` approval, have another approver decide it, then retry |
| "Actual spend refused" | Spend needs headroom, a unique reference and a scoped single-use approval; there is no override | See `docs/BUDGET_MANAGEMENT.md` |
| Dashboard does not start on 8501 | Port in use or the previous instance is still running | `scripts\status.bat`, then `scripts\stop.bat`; check `logs\dashboard.out.log` |
| `scripts\health_check.bat` exits non-zero | A check failed (database, migrations, audit chain, backups, agents) | Run it in a console to read the failing check; `docs/OPERATIONAL_RUNBOOK.md` |
| Audit chain reported broken | The database was edited outside the application or restored from a mismatched backup | Do not continue writing; restore a verified backup (`docs/BACKUP_RESTORE.md`); the anchor key is not part of a backup |
| Backup restore refused | Wrong key, schema mismatch, or no confirmation | Restores go to a new file by default; read the message, see `docs/BACKUP_RESTORE.md` |
| Unity run disabled / "not registered" | Unity execution is off unless explicitly configured; only registered projects inside approved folders | `docs/UNITY_INTEGRATION.md`. No claim of a real Unity run is made unless the editor actually ran |
| An external AI provider is "unavailable" | External providers are off by default and fail closed (master switch, key in your own `.env`, project grant, activation, budget) | `docs/AI_PROVIDER_SETUP.md`; no request is ever sent without all of them |
| Tab jumps back to the first tab after an action | Fixed (B14); occurs if a page inserts elements above its tabs | See `docs/DEVELOPER_GUIDE.md` |
| Browser tests fail to start ("browser did not expose a debugging target") or the port is busy | A stale headless browser or test server still holds the port | Set `STUDIOOS_TEST_APP_PORT` / `STUDIOOS_TEST_CDP_PORT` to free ports, or end the stale process |
| `pytest` is slow | scrypt password hashing and Streamlit page tests are deliberately slow | Run one area: `pytest tests\security -q`; the browser suite is opt-in |
| Symlink tests are skipped | Creating symlinks is not permitted on this machine | Expected; an NTFS-junction escape test runs instead |
