# Testing

## Run
```bat
scripts\run_tests.bat                      :: the default suite (about 12 minutes)
scripts\run_tests.bat tests\unit -q        :: one area
scripts\run_tests.bat -k scheduler         :: by keyword
set STUDIOOS_BROWSER_TESTS=1 && scripts\run_tests.bat tests\browser      :: real Chrome, about 2 minutes
.venv\Scripts\python.exe -m tests.live.unity_real_game --workdir <new empty folder>   :: real Unity, about 3 minutes
```
Direct: `set PYTHONPATH=src;.` then `.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q` (`PYTHONDONTWRITEBYTECODE=1` avoids `.pyc` files).
Never import `studioos.dashboard.app` in a script: it initializes `data/studioos.db`.

## Latest campaign (QA pass 5)
`set STUDIOOS_BROWSER_TESTS=1` and `set STUDIOOS_REAL_UNITY_TESTS=1`, then `pytest -v -rs`: **1273 passed, 5 skipped, 0 failed** (about 40 minutes; the
real-Unity validation and a real 5-minute session-expiry test are included). The five skips: 3 live-provider tests (paid/opt-in), 2 symlink tests (not
permitted on this machine). Without `STUDIOOS_REAL_UNITY_TESTS=1` the real-Unity test is a sixth skip. Browser tests track and kill every process they
start; a per-test watchdog (default 420 s, `STUDIOOS_TEST_DEADLINE`) stops a hung test. Details: `qa/TEST_EXECUTION_REPORT.md`.

## Earlier campaign (QA pass 4)
`set STUDIOOS_BROWSER_TESTS=1` then `pytest -v -rs`: **1234 passed, 6 skipped, 0 failed** (about 30 minutes). The six skips: 3 live-provider
tests (paid/opt-in), 1 real-Unity test (opt-in), 2 symlink tests (not permitted on this machine). Real-browser tests use a fresh profile per test;
set `STUDIOOS_TEST_APP_PORT` / `STUDIOOS_TEST_CDP_PORT` if a stale process holds a port. Details: `qa/TEST_EXECUTION_REPORT.md`.

## Result of the earlier final campaign (historical)
Collected: **1,054 tests** (`tests/unit` 325, `tests/security` 530, `tests/integration` 170, `tests/acceptance` 13, `tests/browser` 9,
`tests/live` 7). The default run after the last source change of WP12: **1,039 passed, 15 skipped, 0 failed**. The 15 skips are exactly:
9 opt-in browser tests, 2 symlink tests (symlink creation is not permitted on this machine; an NTFS-junction escape test runs instead),
3 live provider tests (paid, need keys) and 1 real-Unity test (opt-in). The browser suite was run separately against real Chrome 156:
**9 passed**. The real-Unity validation was run separately: **17 of 17 steps passed**. See `FINAL_IMPLEMENTATION_REPORT.md` for the
last full regression run after the final change. Coverage is **not measured** (`pytest-cov` is not installed and installs are not
permitted); no coverage figure is claimed.

## What kind of evidence each test area is
| Area | Evidence type | Notes |
|---|---|---|
| Unit, security, acceptance, integration (headless dashboard via Streamlit AppTest) | **real code, temporary databases** | no test touches `data/studioos.db`, a paid service or real money; passphrases are throwaway values |
| Browser suite (`tests/browser`) | **real** Chrome over the DevTools protocol against a real Streamlit server | opt-in; one test has a retry for a Streamlit/browser event-delivery flake (see below) |
| Windows scripts (`test_windows_ops.py`) | **real** cmd scripts on a fresh copy of the repo in a temp folder; real dashboard started and stopped on a loopback port | the `pip install` branch of `setup.bat` and the execution of `studioos.ps1` are **not** run (installs not allowed; execution policy Restricted) |
| Backups (`test_wp6_backup.py`) | **real** Windows DPAPI encryption and real restore | DPAPI is bound to this Windows user: nothing is tested across users or machines |
| Unity (`test_unity_real_game.py`, `tests/live/unity_real_game.py`) | **real** Unity 2022.3.28f1 on a disposable game, driven through StudioOS | opt-in; one patch version, Windows Mono only; the older unit tests use a **simulated** editor script |
| AI providers (`test_wp7_*`) | **mock**: a local mock HTTP server on 127.0.0.1 | the real Anthropic and OpenAI services were **never called**; live tests are written, opt-in, and **skipped** (no keys exist here) |
| AI-assisted planning (`test_wp9_director.py`) | **scripted provider** | the quality of a real local model's choices is untested |
| Provider execution, very large databases, memory use, multi-user concurrency beyond the tested threads | **untested** | stated in `PERFORMANCE.md` |

## Layout
| Folder | Purpose |
|---|---|
| `tests/unit` | services in isolation on in-memory databases (core, agents, tasks, workflows, governance, memory, migrations, Unity records, ...) |
| `tests/integration` | wired orchestrator: execution lifecycle, CLI, headless dashboard (every page x every role), Windows scripts, reliability and concurrency (`test_wp12_reliability.py`) |
| `tests/security` | one file per audited vulnerability class and per work package: identity, gate bypass, memory trust, budget, HTML injection, filesystem, Git redaction, timeouts, central authorization and its inventory, audit integrity, legacy-project transition, integer money, backups, provider clients and activation, director plans and outcomes |
| `tests/acceptance` | end-to-end founder scenario; the documentation must match the code (tables, pages, environment variables, API shape) |
| `tests/browser` | real-browser tests (opt-in) |
| `tests/live` | opt-in tests that touch real external software: Unity, paid AI providers |

## Fixtures
`conn` (fresh migrated in-memory DB), `orch` (fully wired orchestrator with 14 agents, the workflows and four operator roles via
`orch.people.{owner,approver,operator,viewer}` and allowed-folder sandboxes), `sandbox`, `make_people(identity)`. File-database tests
simulate restarts and race several connections. A local mock LLM server (`tests/security/mock_llm_server.py`) stands in for the AI APIs.

## What the security tests prove
Every audited flaw has a test that reproduces the attack and shows it failing, and every policy key has a denial test for each kind
of caller that must be refused (`test_phase9_authorization.py`, `test_wp2_studio_actions.py`, a generated inventory with a drift
test). Highlights: name-based identity, gate removal, memory spoofing, spending bypass flags, HTML/markdown injection (also checked per
role on every dashboard page), path escapes, credential leaks (the provider key never reaches the audit log, usage rows or any table),
audit tampering (modification, deletion, newest-row truncation, gaps, forged checkpoints), exact money (JPY/USD/KWD, migration with
totals compared), encrypted backups (wrong key, truncation, edited manifest, interrupted restore), per-call provider gating and
activation limits, plan approval and bounded rework, a hard-killed writer, and a two-connection budget race.

## Known flake and how it is handled
`test_project_isolation_in_the_browser` failed intermittently (about 1 run in 3) because the page sometimes kept the previous project
although the selector already showed the new one; thread dumps showed an idle server, and it also happened with the previous database
layer. The *positive* step is retried up to three times from a fresh sign-in; the "must not see" assertions are single-shot. Eight
consecutive runs and two full browser runs passed afterwards.

## Known gaps
No coverage measurement; no fuzzing beyond the hostile-input tests for the log and C# parsers; no load testing beyond the figures in
`PERFORMANCE.md`; no visual review of the dashboard; the real external AI services and other Unity versions/platforms are untested.

## Adding tests
Use `orch` for anything that touches governance; pass real principals (never name strings); assert the refusal *and* that nothing
changed; never loosen an assertion to make a test pass.

## Deletion tests
`tests/security/test_deletion.py` (backend and security: authorized and unauthorized deletion, forged and cross-project ids, blockers, shared
files, rollback, audit, preview purity, reset and backup restoration) and `tests/browser/test_deletion_browser.py` (real Chrome: typed-name
project deletion, task deletion, viewer refusals, owner-only reset).
