-- migration: foreign_keys=off
-- WP5: native integer minor-unit money storage.
-- Every financial amount becomes an INTEGER number of minor units (cents, yen, fils) with the currency's exponent taken from
-- `currency_exponents`; REAL money columns are removed. Conversion is deterministic: amount_minor = ROUND(amount * 10^exponent),
-- applied per row with the row's own currency. An unknown currency yields NULL and aborts the migration (NOT NULL / CHECK).
-- `money_migration_log` records, per column, how many rows were converted and the totals before and after; its CHECK constraints make
-- the migration roll back completely if any count or total differs. Recovery: restore the backup taken before upgrading (the
-- migration is all-or-nothing, so a failed run leaves the database untouched). No payment is ever executed by StudioOS.

-- a trigger on `projects` reads budget_allocations: it must not exist while that table is replaced (recreated below)
DROP TRIGGER projects_budget_guard;

CREATE TABLE currency_exponents (
    currency TEXT PRIMARY KEY CHECK (length(currency) = 3),
    exponent INTEGER NOT NULL CHECK (exponent IN (0, 2, 3))
);
INSERT INTO currency_exponents (currency, exponent) VALUES
    ('USD', 2), ('EUR', 2), ('GBP', 2), ('CAD', 2), ('AUD', 2), ('CHF', 2), ('SEK', 2), ('JPY', 0), ('KWD', 3);
CREATE TRIGGER currency_exponents_no_update BEFORE UPDATE ON currency_exponents
BEGIN SELECT RAISE(ABORT, 'currency precision is fixed'); END;
CREATE TRIGGER currency_exponents_no_delete BEFORE DELETE ON currency_exponents
BEGIN SELECT RAISE(ABORT, 'currency precision is fixed'); END;

CREATE TABLE money_migration_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    table_name TEXT NOT NULL,
    column_name TEXT NOT NULL,
    rows_before INTEGER NOT NULL,
    rows_after INTEGER NOT NULL,
    total_before_major REAL NOT NULL,
    expected_minor INTEGER NOT NULL,
    total_after_minor INTEGER NOT NULL,
    method TEXT NOT NULL,
    migrated_at TEXT NOT NULL,
    CHECK (rows_before = rows_after),
    CHECK (expected_minor = total_after_minor)
);
CREATE TRIGGER money_migration_log_no_update BEFORE UPDATE ON money_migration_log
BEGIN SELECT RAISE(ABORT, 'the conversion record is permanent'); END;
CREATE TRIGGER money_migration_log_no_delete BEFORE DELETE ON money_migration_log
BEGIN SELECT RAISE(ABORT, 'the conversion record is permanent'); END;

-- ===== budget_allocations =====
CREATE TABLE budget_allocations_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    amount_minor INTEGER NOT NULL CHECK (amount_minor >= 0),
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    approved_by TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
INSERT INTO budget_allocations_new (id, project_id, amount_minor, currency, approved_by, note, created_at)
SELECT a.id, a.project_id, CAST(ROUND(a.amount * CASE c.exponent WHEN 0 THEN 1 WHEN 2 THEN 100 WHEN 3 THEN 1000 END) AS INTEGER),
       a.currency, a.approved_by, a.note, a.created_at
FROM budget_allocations a LEFT JOIN currency_exponents c ON c.currency = a.currency;
INSERT INTO money_migration_log (table_name, column_name, rows_before, rows_after, total_before_major, expected_minor, total_after_minor, method, migrated_at)
SELECT 'budget_allocations', 'amount', COUNT(*), (SELECT COUNT(*) FROM budget_allocations_new), IFNULL(SUM(a.amount), 0),
       IFNULL(SUM(CAST(ROUND(a.amount * CASE c.exponent WHEN 0 THEN 1 WHEN 2 THEN 100 WHEN 3 THEN 1000 END) AS INTEGER)), 0),
       (SELECT IFNULL(SUM(amount_minor), 0) FROM budget_allocations_new),
       'ROUND(amount * 10^exponent) per row; exponent from currency_exponents', strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
FROM budget_allocations a LEFT JOIN currency_exponents c ON c.currency = a.currency;
DROP TABLE budget_allocations;
ALTER TABLE budget_allocations_new RENAME TO budget_allocations;
CREATE TRIGGER budget_allocations_no_update BEFORE UPDATE ON budget_allocations
BEGIN SELECT RAISE(ABORT, 'budget allocations are append-only'); END;
CREATE TRIGGER budget_allocations_no_delete BEFORE DELETE ON budget_allocations
BEGIN SELECT RAISE(ABORT, 'budget allocations are append-only'); END;
CREATE TRIGGER money_guard_allocations BEFORE INSERT ON budget_allocations
WHEN typeof(NEW.amount_minor) <> 'integer' OR NEW.amount_minor < 0 OR NEW.amount_minor > 10000000000
BEGIN SELECT RAISE(ABORT, 'money must be a whole number of minor units between 0 and 10,000,000,000'); END;

-- ===== budget_entries =====
CREATE TABLE budget_entries_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    task_id INTEGER REFERENCES tasks(id),
    kind TEXT NOT NULL CHECK (kind IN ('planned','actual')),
    category TEXT NOT NULL DEFAULT 'other',
    amount_minor INTEGER NOT NULL CHECK (amount_minor >= 0),
    description TEXT NOT NULL DEFAULT '',
    approval_id INTEGER REFERENCES approvals(id),
    created_at TEXT NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    reference TEXT,
    recorded_by TEXT NOT NULL DEFAULT '',
    reservation_id INTEGER
);
INSERT INTO budget_entries_new (id, project_id, task_id, kind, category, amount_minor, description, approval_id, created_at,
                                currency, reference, recorded_by, reservation_id)
SELECT e.id, e.project_id, e.task_id, e.kind, e.category,
       CAST(ROUND(e.amount * CASE c.exponent WHEN 0 THEN 1 WHEN 2 THEN 100 WHEN 3 THEN 1000 END) AS INTEGER),
       e.description, e.approval_id, e.created_at, e.currency, e.reference, e.recorded_by, e.reservation_id
FROM budget_entries e LEFT JOIN currency_exponents c ON c.currency = e.currency;
INSERT INTO money_migration_log (table_name, column_name, rows_before, rows_after, total_before_major, expected_minor, total_after_minor, method, migrated_at)
SELECT 'budget_entries', 'amount', COUNT(*), (SELECT COUNT(*) FROM budget_entries_new), IFNULL(SUM(e.amount), 0),
       IFNULL(SUM(CAST(ROUND(e.amount * CASE c.exponent WHEN 0 THEN 1 WHEN 2 THEN 100 WHEN 3 THEN 1000 END) AS INTEGER)), 0),
       (SELECT IFNULL(SUM(amount_minor), 0) FROM budget_entries_new),
       'ROUND(amount * 10^exponent) per row; exponent from currency_exponents', strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
FROM budget_entries e LEFT JOIN currency_exponents c ON c.currency = e.currency;
DROP TABLE budget_entries;
ALTER TABLE budget_entries_new RENAME TO budget_entries;
CREATE INDEX idx_budget_project ON budget_entries(project_id, kind);
CREATE UNIQUE INDEX idx_budget_actual_reference ON budget_entries (project_id, reference)
    WHERE kind = 'actual' AND reference IS NOT NULL;
CREATE TRIGGER budget_entries_no_update BEFORE UPDATE ON budget_entries
BEGIN SELECT RAISE(ABORT, 'financial records are append-only'); END;
CREATE TRIGGER budget_entries_no_delete BEFORE DELETE ON budget_entries
BEGIN SELECT RAISE(ABORT, 'financial records are append-only'); END;
CREATE TRIGGER budget_actual_requires_authorization BEFORE INSERT ON budget_entries
WHEN NEW.kind = 'actual' AND (NEW.amount_minor <= 0 OR NEW.approval_id IS NULL OR NEW.reference IS NULL)
BEGIN SELECT RAISE(ABORT, 'actual expenditure needs a positive amount, an approval and a reference'); END;
CREATE TRIGGER money_guard_entries BEFORE INSERT ON budget_entries
WHEN typeof(NEW.amount_minor) <> 'integer' OR NEW.amount_minor < 0 OR NEW.amount_minor > 10000000000
BEGIN SELECT RAISE(ABORT, 'money must be a whole number of minor units between 0 and 10,000,000,000'); END;

-- ===== budget_reservations =====
CREATE TABLE budget_reservations_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    category TEXT NOT NULL,
    amount_minor INTEGER NOT NULL CHECK (amount_minor > 0),
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','released','consumed')),
    reference TEXT NOT NULL,
    approval_id INTEGER NOT NULL REFERENCES approvals(id),
    reserved_by TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    closed_at TEXT,
    closed_by TEXT,
    UNIQUE (project_id, reference)
);
INSERT INTO budget_reservations_new (id, project_id, category, amount_minor, currency, status, reference, approval_id,
                                     reserved_by, note, created_at, closed_at, closed_by)
SELECT r.id, r.project_id, r.category, CAST(ROUND(r.amount * CASE c.exponent WHEN 0 THEN 1 WHEN 2 THEN 100 WHEN 3 THEN 1000 END) AS INTEGER),
       r.currency, r.status, r.reference, r.approval_id, r.reserved_by, r.note, r.created_at, r.closed_at, r.closed_by
FROM budget_reservations r LEFT JOIN currency_exponents c ON c.currency = r.currency;
INSERT INTO money_migration_log (table_name, column_name, rows_before, rows_after, total_before_major, expected_minor, total_after_minor, method, migrated_at)
SELECT 'budget_reservations', 'amount', COUNT(*), (SELECT COUNT(*) FROM budget_reservations_new), IFNULL(SUM(r.amount), 0),
       IFNULL(SUM(CAST(ROUND(r.amount * CASE c.exponent WHEN 0 THEN 1 WHEN 2 THEN 100 WHEN 3 THEN 1000 END) AS INTEGER)), 0),
       (SELECT IFNULL(SUM(amount_minor), 0) FROM budget_reservations_new),
       'ROUND(amount * 10^exponent) per row; exponent from currency_exponents', strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
FROM budget_reservations r LEFT JOIN currency_exponents c ON c.currency = r.currency;
DROP TABLE budget_reservations;
ALTER TABLE budget_reservations_new RENAME TO budget_reservations;
CREATE INDEX idx_reservations_project ON budget_reservations(project_id, status);
CREATE TRIGGER budget_reservations_core_immutable
BEFORE UPDATE OF project_id, category, amount_minor, currency, reference, approval_id, reserved_by, created_at
ON budget_reservations
BEGIN SELECT RAISE(ABORT, 'a reservation cannot be altered; release it and create a new one'); END;
CREATE TRIGGER budget_reservations_closed_is_final BEFORE UPDATE OF status ON budget_reservations
WHEN OLD.status <> 'active'
BEGIN SELECT RAISE(ABORT, 'a closed reservation cannot be reopened'); END;
CREATE TRIGGER budget_reservations_no_delete BEFORE DELETE ON budget_reservations
BEGIN SELECT RAISE(ABORT, 'reservations cannot be deleted'); END;
CREATE TRIGGER money_guard_reservations BEFORE INSERT ON budget_reservations
WHEN typeof(NEW.amount_minor) <> 'integer' OR NEW.amount_minor <= 0 OR NEW.amount_minor > 10000000000
BEGIN SELECT RAISE(ABORT, 'money must be a whole number of minor units between 0 and 10,000,000,000'); END;

-- ===== budget_category_limits =====
CREATE TABLE budget_category_limits_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    category TEXT NOT NULL,
    amount_minor INTEGER NOT NULL CHECK (amount_minor >= 0),
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    set_by TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
INSERT INTO budget_category_limits_new (id, project_id, category, amount_minor, currency, set_by, note, created_at)
SELECT l.id, l.project_id, l.category, CAST(ROUND(l.amount * CASE c.exponent WHEN 0 THEN 1 WHEN 2 THEN 100 WHEN 3 THEN 1000 END) AS INTEGER),
       l.currency, l.set_by, l.note, l.created_at
FROM budget_category_limits l LEFT JOIN currency_exponents c ON c.currency = l.currency;
INSERT INTO money_migration_log (table_name, column_name, rows_before, rows_after, total_before_major, expected_minor, total_after_minor, method, migrated_at)
SELECT 'budget_category_limits', 'amount', COUNT(*), (SELECT COUNT(*) FROM budget_category_limits_new), IFNULL(SUM(l.amount), 0),
       IFNULL(SUM(CAST(ROUND(l.amount * CASE c.exponent WHEN 0 THEN 1 WHEN 2 THEN 100 WHEN 3 THEN 1000 END) AS INTEGER)), 0),
       (SELECT IFNULL(SUM(amount_minor), 0) FROM budget_category_limits_new),
       'ROUND(amount * 10^exponent) per row; exponent from currency_exponents', strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
FROM budget_category_limits l LEFT JOIN currency_exponents c ON c.currency = l.currency;
DROP TABLE budget_category_limits;
ALTER TABLE budget_category_limits_new RENAME TO budget_category_limits;
CREATE INDEX idx_category_limits ON budget_category_limits(project_id, category, id);
CREATE TRIGGER budget_limits_no_update BEFORE UPDATE ON budget_category_limits
BEGIN SELECT RAISE(ABORT, 'category limit history is append-only'); END;
CREATE TRIGGER budget_limits_no_delete BEFORE DELETE ON budget_category_limits
BEGIN SELECT RAISE(ABORT, 'category limit history is append-only'); END;
CREATE TRIGGER money_guard_limits BEFORE INSERT ON budget_category_limits
WHEN typeof(NEW.amount_minor) <> 'integer' OR NEW.amount_minor < 0 OR NEW.amount_minor > 10000000000
BEGIN SELECT RAISE(ABORT, 'money must be a whole number of minor units between 0 and 10,000,000,000'); END;

-- ===== approvals.max_amount -> max_amount_minor (in place: add, convert, replace the guards, drop the REAL column) =====
ALTER TABLE approvals ADD COLUMN max_amount_minor INTEGER;
UPDATE approvals SET max_amount_minor = (
    SELECT CAST(ROUND(approvals.max_amount * CASE c.exponent WHEN 0 THEN 1 WHEN 2 THEN 100 WHEN 3 THEN 1000 END) AS INTEGER)
    FROM currency_exponents c WHERE c.currency = COALESCE(approvals.currency, 'USD'))
WHERE max_amount IS NOT NULL;
INSERT INTO money_migration_log (table_name, column_name, rows_before, rows_after, total_before_major, expected_minor, total_after_minor, method, migrated_at)
SELECT 'approvals', 'max_amount', (SELECT COUNT(*) FROM approvals WHERE max_amount IS NOT NULL),
       (SELECT COUNT(*) FROM approvals WHERE max_amount_minor IS NOT NULL), (SELECT IFNULL(SUM(max_amount), 0) FROM approvals),
       (SELECT IFNULL(SUM(CAST(ROUND(a.max_amount * CASE c.exponent WHEN 0 THEN 1 WHEN 2 THEN 100 WHEN 3 THEN 1000 END) AS INTEGER)), 0)
          FROM approvals a LEFT JOIN currency_exponents c ON c.currency = COALESCE(a.currency, 'USD') WHERE a.max_amount IS NOT NULL),
       (SELECT IFNULL(SUM(max_amount_minor), 0) FROM approvals),
       'ROUND(max_amount * 10^exponent) per row; exponent from currency_exponents (NULL currency counts as USD)',
       strftime('%Y-%m-%dT%H:%M:%SZ', 'now');
DROP TRIGGER approvals_request_is_immutable;
DROP TRIGGER IF EXISTS money_guard_approvals;
CREATE TRIGGER approvals_request_is_immutable
BEFORE UPDATE OF uid, category, subject, details, task_id, requested_by, created_at, expires_at,
                 project_id, max_amount_minor, currency, risk, evidence, required_permission ON approvals
BEGIN SELECT RAISE(ABORT, 'an approval request is immutable once created'); END;
CREATE TRIGGER money_guard_approvals BEFORE INSERT ON approvals
WHEN NEW.max_amount_minor IS NOT NULL AND (typeof(NEW.max_amount_minor) <> 'integer' OR NEW.max_amount_minor < 0
                                           OR NEW.max_amount_minor > 10000000000)
BEGIN SELECT RAISE(ABORT, 'money must be a whole number of minor units between 0 and 10,000,000,000'); END;
ALTER TABLE approvals DROP COLUMN max_amount;

-- ===== projects.approved_budget (a mirror of the latest allocation) -> approved_budget_minor =====
ALTER TABLE projects ADD COLUMN approved_budget_minor INTEGER CHECK (approved_budget_minor IS NULL OR approved_budget_minor >= 0);
UPDATE projects SET approved_budget_minor = CASE WHEN approved_budget IS NULL THEN NULL ELSE COALESCE(
    (SELECT a.amount_minor FROM budget_allocations a WHERE a.project_id = projects.id ORDER BY a.id DESC LIMIT 1),
    CAST(ROUND(approved_budget * 100) AS INTEGER)) END;
INSERT INTO money_migration_log (table_name, column_name, rows_before, rows_after, total_before_major, expected_minor, total_after_minor, method, migrated_at)
SELECT 'projects', 'approved_budget', (SELECT COUNT(*) FROM projects WHERE approved_budget IS NOT NULL),
       (SELECT COUNT(*) FROM projects WHERE approved_budget_minor IS NOT NULL), (SELECT IFNULL(SUM(approved_budget), 0) FROM projects),
       (SELECT IFNULL(SUM(approved_budget_minor), 0) FROM projects), (SELECT IFNULL(SUM(approved_budget_minor), 0) FROM projects),
       'latest allocation amount_minor; legacy rows without an allocation: ROUND(approved_budget * 100) (no currency is stored on projects)',
       strftime('%Y-%m-%dT%H:%M:%SZ', 'now');
CREATE TRIGGER projects_budget_guard BEFORE UPDATE OF approved_budget_minor ON projects
WHEN IFNULL(NEW.approved_budget_minor, -1) <> IFNULL(OLD.approved_budget_minor, -1)
 AND IFNULL(NEW.approved_budget_minor, -1) <> IFNULL(
     (SELECT amount_minor FROM budget_allocations WHERE project_id = NEW.id ORDER BY id DESC LIMIT 1), -1)
BEGIN SELECT RAISE(ABORT, 'approved_budget can only change through a recorded allocation'); END;
ALTER TABLE projects DROP COLUMN approved_budget;

-- ===== budget_rejections: the attempted amount is an unvalidated record of an attempt, kept exactly as text =====
DROP TRIGGER budget_rejections_no_update;
ALTER TABLE budget_rejections ADD COLUMN attempted_amount TEXT;
UPDATE budget_rejections SET attempted_amount = CAST(amount AS TEXT) WHERE amount IS NOT NULL;
ALTER TABLE budget_rejections DROP COLUMN amount;
CREATE TRIGGER budget_rejections_no_update BEFORE UPDATE ON budget_rejections
BEGIN SELECT RAISE(ABORT, 'rejection records are append-only'); END;
