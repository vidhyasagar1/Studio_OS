# Performance and reliability (WP12)

Measured on the development machine (Windows 11, laptop CPU, SQLite 3.49, Python 3.13) with `STUDIOOS` services on a file database.
The tests in `tests/integration/test_wp12_reliability.py` use thresholds 10-20x these numbers: they catch pathological behaviour, not
small slowdowns. Numbers are indicative for one machine, not guarantees.

## Measured
| Operation | Result |
|---|---|
| Create 20 workflow runs (13 tasks each, 260 tasks) | 0.5 s |
| Create 2,000 tasks (each with its audit event, one transaction per task) | 2.4 s (about 1.2 ms each) |
| `list_tasks` on 2,260 tasks | 0.03 s |
| Scheduler preview on 2,260 tasks / Director `monitor` | 0.001 s / 0.09 s |
| Progress of 20 runs | 0.03 s |
| `audit.verify_integrity` over ~5,900 events | 0.04 s |
| Audit query (100 rows) | 0.001 s |
| Ingest a 22.7 MB Unity log with 3,525 diagnostics | 0.9 s |
| Ingest a 10 MB log of crafted near-matching lines | **0.33 s (was ~170 s)** |
| C# inspector on hostile 0.4-1.1 MB sources (brackets, quotes, repeats, deep parens...) | at most 0.3 s each |

Not measured: the time of provider execution (dominated by the provider; the real external services were never called), Unity builds
beyond the 20-25 s of the small disposable game, databases larger than a few thousand audit events or tasks, memory use.

## Defects found by measuring and testing (all fixed, each with a regression test)
1. **Quadratic regex in compiler-log ingestion.** `[^\s(]+\.cs\(` rescanned a long run of non-space characters from every position: a
   10 MB crafted log took about 170 s, so a Unity project could stall StudioOS by what its compiler printed. The file token now starts at a
   line start or after whitespace and is at most 300 characters (linear: 0.33 s).
2. **The shared connection was not thread-safe.** The dashboard runs sessions in threads over one cached orchestrator and one SQLite
   connection; concurrent reads raised `InterfaceError: bad parameter or other API misuse`, and a session check failed with "sign in
   again". `StudioConnection` now runs every call under its re-entrant lock and `execute` returns a fully fetched result (no cursor is
   left open for another thread to disturb). A thread inside `transaction()` holds the lock for the whole block. No measurable overhead.
   Eight threads x 20 task-and-comment writes now lose nothing and the audit chain verifies.

## Reliability checks (tests)
* **Two connections, one budget:** two orchestrators on one database file (like the dashboard plus the CLI) race to reserve 7.00 from a
  100.00 budget with 30 approved approvals: exactly 14 succeed, 16 are refused, reserved = 98.00, and the chain verifies. Writers use
  `BEGIN IMMEDIATE` plus `busy_timeout` 5 s.
* **Hard kill:** a process creating tasks flat out is killed with `taskkill /F` three times at different moments; each time the database
  passes `integrity_check` and `foreign_key_check`, the audit chain verifies, and the number of tasks equals the number of `task.created`
  audit events (a task and its audit row commit together).
* **Clean close:** closing an orchestrator leaves no write-ahead data behind.
* **Existing guarantees (earlier work packages):** Unity runs are terminated on timeout including their process tree; an interrupted
  restore never leaves a half-written database; the scheduler is sequential and bounded; recovery after a restart never re-executes work.

## Graceful shutdown review
StudioOS keeps no in-memory state that matters after a stop: SQLite commits are transactional (a forced stop loses at most the request in
flight), the dashboard is stopped by `stop.bat` (polite, then forced after 8 s), Unity child processes belong to a run that ends or times
out, and in-progress executions are surfaced by `recover_after_restart` for a human instead of being repeated. There is no background
daemon to drain.

## Known limits
* One writer at a time per database (SQLite); heavy parallel writing from many processes would queue behind `busy_timeout`.
* `execute` now fetches all rows of a query at once: a query returning millions of rows uses memory proportional to its size.
  `audit.verify_integrity` already read the whole log into memory before this change (about 5,900 events verify in 0.04 s); verification
  of a log with millions of events has not been measured and would need chunking.
* Streamlit sessions are threads of one process: a slow request holds the connection lock and delays other sessions for its duration.
