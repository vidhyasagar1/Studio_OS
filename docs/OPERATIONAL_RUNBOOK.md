# Operational runbook

Windows 11, PowerShell or cmd. Commands assume the repository root. Never run tests or ad-hoc scripts against your real
`data\studioos.db`: tests use temporary databases, and importing the dashboard app **initializes the default database** (it registers
the 14 agent definitions and writes audit rows), so do not import `studioos.dashboard.app` from scripts.

## 1. Start, stop, health
```bat
scripts\setup.bat
set PYTHONPATH=src
.venv\Scripts\python.exe -m studioos.studio.main operator-add YourName      :: first operator = owner (hidden passphrase prompt)
scripts\health_check.bat                                                   :: expect schema current/latest, audit:chain OK, exit 0
scripts\start.bat                                                          :: dashboard in the background, http://localhost:8501 (127.0.0.1 only)
scripts\status.bat                                                         :: running and answering? (exit 0 = yes)
scripts\stop.bat                                                           :: stops exactly the process start.bat recorded
```
`scripts\run_dashboard.bat` runs the dashboard in the current window instead (Ctrl+C stops it). Full installation and script reference:
`INSTALLATION.md`. Backups: `scripts\backup.bat` and `scripts\restore.bat` (see `BACKUP_RESTORE.md`).
The dashboard page **System Health** shows the same checks (database integrity, foreign keys, schema, agent definitions, audit chain,
backups with an integrity check of the newest, Unity configuration). Health needs a signed-in operator.

## 2. Backups and restore
* Create: Reports and Settings -> "Create database backup", or `.venv\Scripts\python.exe -m studioos.studio.main backup`. The backup uses
  the SQLite backup API and is verified (`PRAGMA integrity_check`). Backups are **encrypted** (Windows DPAPI, tied to this Windows user - see `BACKUP_RESTORE.md`); keep `data\backups` out of Git (it is
  git-ignored).
* Keep manual backups under a name that does not start with `studioos_` followed by a timestamp, or note that automatic pruning keeps
  the 10 newest `studioos_*.db` files.
* Restore: stop the app, copy a backup over `data\studioos.db`, start the app (migrations only run forward). Check System Health.
* **Before any upgrade that adds migrations, take a backup.** A failed migration rolls back completely and leaves the version unchanged.

## 3. Upgrading (migrations 013-020)
1. Back up (section 2). 2. Pull the new code. 3. Start the app or run `scripts\health_check.bat`: pending migrations are applied in order,
each all-or-nothing. 4. Verify: schema = latest, `audit:chain` OK, 0 foreign-key violations.
What changed: 013 audit hash chain + correlation id + session registry; 014 money guards; 015 project provider permissions;
016 audit query indexes; 017 audit boundary and checkpoints; 018 integer money (verified conversion, aborts on any difference); 019 provider activations;
020 director plans and stage outcomes. Audit rows written before 013 are reported as "legacy (unchained)", which is expected.

## 4. Operator and access administration (Security and Access page, studio owner)
| Task | How | Notes |
|---|---|---|
| Create operator | Operators and sessions -> Create operator | passphrase >= 12 characters; reserved names refused |
| Inspect permissions | select the operator | role permissions, project roles, active sessions, lock state; no credential material |
| Change global role | select, confirm, Change role | their sessions end; you cannot change your own role |
| Disable / re-enable | confirm, Disable operator / Re-enable | disabling ends their sessions; the last active owner and yourself are protected |
| End all sessions | enter a reason, confirm | e.g. lost laptop |
| Project membership | Projects page -> Access control | project owners/admins; roles owner/admin/operator/reviewer/viewer |
| Legacy open project -> members | Security and Access -> Project access -> "Legacy open projects" | read the list of who loses access, confirm, then add members on the Projects page |

### Moving a legacy `open` project to members-only (controlled)
1. `o.access.open_projects()` lists them. 2. `o.access.transition_report(pid)` (or the page) shows who would lose access.
3. Pre-assign people with the Python API: `o.access.transition_to_members(pid, owner, {"Name": "operator"}, confirm=False)` is a dry run;
`confirm=True` adds them and switches the mode in one transaction. 4. Verify with a member and a non-member. The transition is audited
(`project.transition_to_members`) and recorded in the membership history.

## 5. Incident response
| Symptom | Likely cause | Action |
|---|---|---|
| System Health: **audit chain BROKEN at row N** | a row was edited, deleted or injected (or a trigger was dropped) | stop writes; copy the database; compare with the newest backup (`audit_log` rows up to N); treat as a security incident; do not "fix" by editing the table |
| Many `auth.failed` / lockouts | password guessing or a forgotten passphrase | Security events tab; the account unlocks after 15 minutes; end sessions and change the role if compromised |
| An operator cannot sign in | disabled, locked, or wrong passphrase | owner: inspect the operator; re-enable if disabled |
| No owner can sign in | passphrases lost | restore a backup. A new owner can be bootstrapped from a terminal (`operator-add`) only when **no active operator at all** exists; with other operators active it is refused by design |
| Permission denied for a studio owner on a project | studio ownership is not project membership | a project admin adds them as a member (or the owner uses the membership administration right) |
| Dashboard shows "members-only" errors for scripts | scripts call services without a principal | pass a verified principal, or use an infrastructure view (`o.tasks.for_component("name")`) |
| Backup integrity not ok | corrupted backup file | create a new backup; investigate disk health |

## 6. Recovery of work (Scheduler and Studio Director -> Failures and recovery)
Nothing is retried automatically and there is no background scheduler. Inspect a failed task; retry (max 3) or resume. For a
**non-idempotent** action, tick "I verified it did NOT take effect" only after checking the outside world. Abandoning unfinished
executions is audited (`execution.abandoned`) and atomic. After a crash, start the app: restart recovery frees stuck agents and marks
interrupted Unity runs failed; it never re-runs work. `partial_work` lists what a human should look at.

## 7. Unity
Disabled by default. To allow runs set `STUDIOOS_UNITY_EDITOR_PATH` (absolute `Unity.exe`) and `STUDIOOS_UNITY_EXECUTION_ENABLED=true`,
register the project inside an approved root, make sure the build configuration is valid (scenes in Build Settings), tie each run to a
task. **Manual validation procedure** for a real project (what Phase 9 did with a minimal probe project): (1) open it once with
`Unity.exe -batchmode -nographics -quit -projectPath <p> -logFile <log>` and read the log; (2) register and inspect it in StudioOS;
(3) check `validate_build_configuration` and `validate_assets`; (4) run a build through the runner on a throwaway copy; (5) review the
run evidence under `data\evidence\unity_runs`. Record the actual Unity version and results; never mark Unity "validated" from synthetic
tests alone. The repeatable validation on a disposable game (17 steps through StudioOS, including tests, build, smoke run and injected errors) is
`.venv\Scripts\python.exe -m tests.live.unity_real_game --workdir <new empty folder>`; results in `UNITY_INTEGRATION.md`.

## 8. Performance notes (current figures and limits: `PERFORMANCE.md`) (measured on 26k audit rows, 3k tasks, 3k memory entries)
Audit query by actor ~1.9 ms, by project ~2.1 ms; `verify_chain` ~0.2 s per 26k rows (linear: expect ~8 s per million rows, so verify on
a schedule rather than on every page view when the log is large); task list per project ~4 ms; FTS memory search ~5.6 ms; a policy
check adds ~90 us to a task read; an audit insert costs ~740 us (dominated by the commit). System Health takes ~0.65 s (the SQLite
`integrity_check` and the chain verification scale with database size).
