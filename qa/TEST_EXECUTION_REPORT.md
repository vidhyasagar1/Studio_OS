# Test execution report (pass 5)

## Command (Windows, repo root, venv)
```
set STUDIOOS_BROWSER_TESTS=1
set STUDIOOS_REAL_UNITY_TESTS=1
.venv\Scripts\python.exe -m pytest -v -rs -p no:cacheprovider
```
`STUDIOOS_REAL_UNITY_TESTS=1` additionally enables the real Unity 2022.3 validation (Unity 2022.3.28f1 is installed on this machine). Without it
the default suite has 6 skips instead of 5. Ports can be overridden with `STUDIOOS_TEST_APP_PORT` / `STUDIOOS_TEST_CDP_PORT`.

## Actual result (unfiltered log: `logs/full_run_pass5c.txt`, not committed)
**1273 passed, 5 skipped, 0 failed in 2411 s (40m11s). Exit code 0.**
History: 1198 (pass 3) -> 1211 -> 1234 (pass 4) -> 1273 (pass 5). An earlier pass-5 run had 1 failure (`test_security_dashboard_role_restrictions...`,
a tab-click timing race right after the first cold server start; passes alone and with its file; the test now retries the tab open, assertions
unchanged) and, before that, 2 failures that found a real defect (S7) and a test-choreography problem (memory supersede). Both are explained in
`BUG_REPORT.md`; the final run above is the verification of the committed tree.

## The five skips (all intentional; none hides a failure)
| Test | Reason |
|---|---|
| `tests/live/test_live_providers.py:45` | live Anthropic call: opt-in, **paid**, needs `STUDIOOS_LIVE_PROVIDER_TESTS=1`, `STUDIOOS_ANTHROPIC_API_KEY` and `STUDIOOS_LIVE_ANTHROPIC_MODEL`. Never run: no real-provider claim is made. |
| `tests/live/test_live_providers.py:52` | live OpenAI call: same, with `STUDIOOS_OPENAI_API_KEY` and `STUDIOOS_LIVE_OPENAI_MODEL` |
| `tests/live/test_live_providers.py:59` | live local-model call: needs `STUDIOOS_LIVE_LOCAL_ENDPOINT` and `STUDIOOS_LIVE_LOCAL_MODEL` (a running local model server) |
| `tests/security/test_filesystem.py:110` | symlink creation is not permitted on this machine (an NTFS-junction escape test runs instead) |
| `tests/unit/test_verification_unity.py:326` | same symlink restriction |

## Real vs mocked
- **Real:** SQLite; Streamlit; real Chrome (fresh profile per test) against a real dashboard process; the Windows scripts in a fresh copy; the CLI first-run
  flow in separate processes; **real Unity Editor 2022.3.28f1** on a disposable game project (17/17 steps: EditMode 13/13, PlayMode 7/7, Windows build,
  smoke run, injected-error classification); Git read-only inspection of local repositories.
- **Not real:** AI providers (deterministic provider and local stub servers only; **live providers never called, no money spent**); Unity registry/records
  in the default suite use synthetic folders; the browser Unity journey uses a synthetic folder (the real editor is exercised by the opt-in test above).

## Browser test groups (real Chrome)
`test_auth_and_board_browser.py` (25), `test_module_journeys_browser.py` (10), `test_lifecycle_journeys_browser.py` (14, including a real 5-minute
session-expiry test and a server restart), `test_qa_studio_browser.py`, `test_task_flow_browser.py`, `test_browser.py` (9). Infrastructure:
`tests/browser/cdp.py` tracks and kills every browser/server it starts (as a tree); `tests/browser/conftest.py` adds a per-test watchdog
(default 420 s) and a session finalizer; `tests/unit/test_browser_test_infrastructure.py` (4) proves the protection without Chrome.
