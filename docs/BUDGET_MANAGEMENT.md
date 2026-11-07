# Budget Management

## Concepts (never mixed)
| Concept | API | Effect |
|---|---|---|
| Approved budget | `set_approved_budget` | the ceiling; immutable allocation history |
| Category limit ("allocated") | `set_category_limit` | caps one expense category; sum of limits <= approved |
| Proposed cost | `add_planned` | a plan only: no authority, never reduces what is available |
| Approved commitment / reserved funds | `reserve`, `release_reservation` | holds funds; consumes a scoped approval |
| Actual expenditure | `add_actual` | the append-only ledger |
| Non-financial usage | `add_usage_record` | time/quotas; can never move money |

`available = approved - actual - active reservations`; `remaining = approved - actual`.

## Rules
* Everything is in **one currency per project** (`USD EUR GBP CAD AUD JPY CHF SEK`); it is fixed once records exist.
  Amounts are finite, > 0, limited to the currency's decimals (USD 2, JPY 0, KWD 3) and bounded; stored as integer minor units, never rounded.
* `set_approved_budget`: a verified human with `approve_budget`. The **first** allocation needs nothing else; a **revision**
  also needs an approved, scoped `budget_change` approval (consumed; its max amount must cover the new total). The budget
  cannot go below actual spend plus reservations.
* `add_actual` needs **all** of: a verified human with `record_expenditure`; an active project; the project's currency;
  an expense category; a unique **reference** (invoice/receipt id); headroom (including other reservations and the category
  limit); and either a fresh, scoped, single-use approval **or** an active reservation (whose approval was consumed when it
  was made). Duplicate references and overspend are rejected under a `BEGIN IMMEDIATE` transaction; a failure after the
  approval is consumed rolls everything back.
* `reserve` follows the same checks and consumes the approval; a reservation can be released (with a reason) or consumed by
  one expenditure of at most its amount in the same category/currency; a revoked approval blocks its reservation.
* There is **no bypass flag**. Every **rejected** attempt (expenditure or reservation) is recorded in `budget_rejections`
  and the audit log, with who tried what and why.

## Approval -> category mapping
`subscription, api, ai_services, software_licenses` -> `paid_subscription`; every other category (`asset, service, other,
contractors, art_animation, audio, hardware, marketing, testing, publishing, infrastructure`) -> `purchase`. A spend approval
names a project, a maximum amount and a currency; above `STUDIOOS_SPEND_OWNER_THRESHOLD` an owner must decide it.

## Reporting
`summary(project)` (approved, reserved, available, allocated, planned, actual, remaining, by category, flags) and
`report(project)` (per-category limit/planned/reserved/actual, number of revisions, rejected attempts, ledger entries).

## Database protection
`budget_entries`, `budget_allocations`, `budget_category_limits`, `budget_rejections` are append-only; `projects.approved_budget`
can only change together with a new allocation; an `actual` row without a positive amount, approval and reference is
refused; reservations cannot be altered, reopened or deleted.

## Limits
Dashboard: shows approved/planned/actual, the ledger, history and rejections, and records approvals/planned/actual, but has
**no UI for reservations or category limits yet**. No currency conversion, taxes, forecasting or invoicing. Money is stored as integer minor units (schema 18).
Revoking an approval does not reverse an expenditure already recorded.
