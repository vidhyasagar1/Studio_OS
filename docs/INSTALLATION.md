# Installation and operation on Windows 11

Status: **Implemented and tested.** The cmd scripts below are exercised by `tests/integration/test_windows_ops.py` against a fresh copy of the
repository in a temporary folder (setup, health, background start/status/stop on a loopback port, stale-record safety, encrypted backup
and restore with confirmations). Two things are **not** exercised on this machine and are stated plainly: the normal `pip install` path of
`setup.bat` (installing software is not allowed here; the test runs setup with `STUDIOOS_PYTHON`, which installs nothing), and the
PowerShell script's *execution* (the execution policy is `Restricted`; the script is syntax-checked and mirrors the .bat behaviour).

## Requirements
Windows 11, Python 3.11+ on `PATH` (3.13 is what StudioOS is developed on), and network access to PyPI for the first `setup.bat` only.
Unity 2022.3 is optional (only for the Unity features). Nothing else is installed or changed outside the repository folder.

## First installation
```bat
git clone https://github.com/vidhyasagar1/Studio_OS.git
cd Studio_OS
scripts\setup.bat
```
`setup.bat` creates `.venv` if it is missing, installs `requirements.txt` only if the imports fail, creates the database
(`data\studioos.db`, migrations applied), runs the health check and lists the operators. Exit code 0 means ready.
Then create the first operator (it becomes the studio **owner**; the passphrase is typed at a hidden prompt, 12+ characters):
```bat
set PYTHONPATH=src
.venv\Scripts\python.exe -m studioos.studio.main operator-add YourName
```
Optional: copy `.env.example` to `.env` (never commit it) to change folders, thresholds or enable an AI provider (see `AI_PROVIDER_SETUP.md`).

## Everyday use
| Script | What it does |
|---|---|
| `scripts\start.bat [port]` | starts the dashboard in the **background** on `127.0.0.1` (default 8501), waits until it answers, records pid + creation time in `data\run\dashboard.json`, logs to `logs\dashboard.out.log` |
| `scripts\status.bat [--port N]` | shows whether it runs and answers; exit 0 = running and healthy |
| `scripts\stop.bat` | stops exactly the process `start.bat` recorded (polite `taskkill /T`, forced after 8 s). If the record is stale or names a process whose creation time differs, **nothing is killed** and the record is removed |
| `scripts\run_dashboard.bat` | runs the dashboard in the current window (Ctrl+C stops it); no record is kept |
| `scripts\health_check.bat` | database integrity, foreign keys, schema, agent definitions, audit chain, folders; exit 0 = healthy |
| `scripts\backup.bat [list \| verify <id>]` | encrypted, verified backup (asks for an operator name and passphrase); see `BACKUP_RESTORE.md` |
| `scripts\restore.bat <id> [replace-live]` | restore to a NEW validated copy (type `RESTORE`), or replace the live database (type `REPLACE`; refused while the dashboard runs; the current database is backed up first). Owner only |
| `scripts\run_tests.bat [pytest args]` | the automated tests (browser tests need `STUDIOOS_BROWSER_TESTS=1`) |
| `scripts\check_env.bat` | read-only look at git, Python, SQLite, Unity Hub |
| `scripts\studioos.ps1 <command>` | the same operations from PowerShell: `setup start stop status health backup backup-list backup-verify restore test check` |

Open `http://localhost:8501`, sign in with the operator you created. The dashboard is **local only** (no TLS, no remote hardening): do not
expose the port. A forced stop is safe for the data: SQLite commits are transactional, so at most the last uncommitted request is lost.

## Using another interpreter (`STUDIOOS_PYTHON`)
Set `STUDIOOS_PYTHON` to an existing `python.exe` and every script uses it. With it, `setup.bat` creates **no** virtual environment and
installs **nothing**; if pydantic, PyYAML or streamlit are missing it stops with an error. This is what the automated installation test uses.

## Updating
`git pull`, then `scripts\setup.bat` (it only installs when imports fail) - migrations apply automatically on the next start and are
forward-only. Take a backup first (`scripts\backup.bat`).

## Troubleshooting
* *"port is already used by another program"* - pick another: `scripts\start.bat 8502`.
* *"the dashboard exited during start-up"* - read `logs\dashboard.out.log`; usually missing packages (run `setup.bat`) or a broken `.env`.
* *`stop.bat` says nothing was stopped* - the dashboard was not started by `start.bat` (or already exited). Stop a dashboard that runs in
  a console with Ctrl+C.
* *`.venv` missing after cloning* - run `scripts\setup.bat`.
* PowerShell refuses the script - the execution policy is `Restricted` by default; use the .bat scripts, or have your administrator allow
  local scripts for your user. StudioOS never changes that setting.
