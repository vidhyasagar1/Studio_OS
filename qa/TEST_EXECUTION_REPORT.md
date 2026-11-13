# Test execution report (pass 4, after S2-S5 and B14)

## Command (Windows, repo root, venv)
```
set STUDIOOS_BROWSER_TESTS=1
.venv\Scripts\python.exe -m pytest -v -rs -p no:cacheprovider
```
(run with `STUDIOOS_TEST_APP_PORT=8651 STUDIOOS_TEST_CDP_PORT=9399` because stale test processes held the default ports.)

## Actual result (unfiltered log: `logs/full_run_pass4b.txt`, not committed)
**1234 passed, 6 skipped, 0 failed in 1782 s (29m42s).** Exit code 0.
History: 1198 passed (pass 3) -> 1211 (after S2/S3) -> 1234 (after journeys, S4/S5, crash recovery, B14).

## The six skips (all intentional, none hides a failure)
| Test | Reason |
|---|---|
| `tests/live/test_live_providers.py:45` | live Anthropic call: opt-in, paid, needs `STUDIOOS_LIVE_PROVIDER_TESTS=1`, a key and a model. **Not run: no real-provider claim is made.** |
| `tests/live/test_live_providers.py:52` | live OpenAI call: same |
| `tests/live/test_live_providers.py:59` | live local-model call: needs an endpoint and a model |
| `tests/live/test_unity_real_game.py:12` | real Unity editor validation: opt-in (`STUDIOOS_REAL_UNITY_TESTS=1`), needs Unity 2022.3. **Not run: no real-Unity claim is made.** |
| `tests/security/test_filesystem.py:110` | symlink creation not permitted on this machine (an NTFS-junction escape test runs instead) |
| `tests/unit/test_verification_unity.py:326` | same symlink restriction |

## Test groups in this run
Unit, service/integration, database/migrations, security (authorisation, isolation, concurrency, crash recovery), AppTest page tests, acceptance,
and real-browser tests (Chrome, fresh profile per test): `test_auth_and_board_browser.py` (25), `test_module_journeys_browser.py` (10),
`test_qa_studio_browser.py`, `test_task_flow_browser.py`, `test_browser.py`.

## Integrations: real vs mocked
- Real: SQLite, Streamlit, real Chrome, read-only Git inspection of local repositories, local filesystem policy.
- Mocked or local-only: AI providers (deterministic provider; external request shapes tested against local stub servers) and Unity (registry and
  records tested on disposable folders; **no real editor run**).
