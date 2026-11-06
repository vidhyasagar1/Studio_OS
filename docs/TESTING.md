# Testing

## Run
```bat
scripts\run_tests.bat                      :: everything (about 3 minutes)
scripts\run_tests.bat tests\unit -q        :: one area
scripts\run_tests.bat -k scheduler         :: by keyword
```
Direct: `set PYTHONPATH=src;.` then `.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q`
(`-p no:cacheprovider` avoids writing `.pytest_cache`; `PYTHONDONTWRITEBYTECODE=1` avoids `.pyc` files).

## Results
## Test result (measured 2026-11-06, full run)
`pytest -q`: **443 passed, 1 skipped, 0 failed, 0 errors** in 3m13s (baseline before this work: 336 passed, 1 skipped).

| Directory | Tests |
|---|---|
| `tests/unit` | 175 |
| `tests/integration` | 51 |
| `tests/security` | 205 |
| `tests/acceptance` | 13 |

The 1 skip is the symlink-escape test (needs a privilege this machine lacks); an NTFS junction escape test ran and passed.
Coverage was not measured (`pytest-cov` is not installed and installs are not permitted).

**Coverage is not measured.** `pytest-cov`/`coverage` are not installed and software installs are not permitted here;
`pyproject.toml` has an inert `[tool.coverage]` block for local use. No coverage figure is claimed anywhere.

## Layout
| Folder | Purpose |
|---|---|
| `tests/unit` | services in isolation on in-memory databases: core, agents, tasks, workflows, governance, memory, migrations, plus Phase 2-5 (`test_agent_workforce`, `test_task_orchestration`, `test_memory_ii`) |
| `tests/integration` | wired orchestrator: execution lifecycle, integrations (Unity/Git/Steam), CLI, headless Streamlit dashboard |
| `tests/security` | one file per audited vulnerability class plus Phase 4: identity, gate bypass, memory trust, budget controls, HTML injection, filesystem, Git redaction, timeouts, `test_governance_ii` |
| `tests/acceptance` | end-to-end founder scenario; documentation must match the code (tables, pages, env vars, API shape) |

## Fixtures (`tests/conftest.py`)
`conn` (fresh migrated in-memory DB), `orch` (fully wired orchestrator with 14 agents, both workflows, four operator roles via
`orch.people.{owner,approver,operator,viewer}` and allowed-folder sandboxes), `sandbox` (temp allowed/outside folders),
`make_people(identity)`. File-database tests (`file_orch` in `test_task_orchestration.py`) simulate restarts. All databases are
temporary; no test touches `data/studioos.db`, the network, a paid service or real money. Test passphrases are throwaway
strings used only against temporary databases.

## What the security tests prove
Each previously audited flaw has a test that reproduces the attack and shows it failing: name-based identity (`test_identity`),
gate removal (`test_gate_bypass`), `source_type` memory spoofing (`test_memory*`), `paid=False` spending
(`test_budget_controls`), HTML injection with a self-test that fails on the old vulnerable patterns (`test_html_injection`),
path escapes incl. an NTFS junction (`test_filesystem`), credential leaks (`test_git_redaction`), and thread/process timeouts
(`test_timeouts`). Phase 1.1 behaviours are also re-checked after the Phase 2-5 changes.

## Known gaps
One test skips when symlink creation needs a privilege the machine lacks (the junction variant runs). The dashboard is tested
headlessly with Streamlit's AppTest, not in a real browser. Concurrency is tested with deterministic compare-and-swap checks,
not stress tests. No performance, load or fuzz testing.

## Adding tests
Use `orch` for anything that touches governance; pass real principals (never name strings) for governed actions; assert the
refusal *and* that nothing changed; never loosen an assertion to make a test pass.
