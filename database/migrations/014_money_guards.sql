-- Phase 9: database-level guards for money. SQLite has no decimal type, so amounts stay REAL but are only ever clean two-decimal
-- values; all arithmetic in StudioOS is done in exact integer minor units. These triggers refuse any direct write that is negative,
-- above 10,000,000 or carries more than two decimals (the ledger tables are already append-only).
CREATE TRIGGER money_guard_entries BEFORE INSERT ON budget_entries
WHEN NEW.amount IS NULL OR NEW.amount < 0 OR NEW.amount > 10000000 OR ABS(NEW.amount * 100 - ROUND(NEW.amount * 100)) > 0.000001
BEGIN SELECT RAISE(ABORT, 'money amounts must be 0..10,000,000 with at most 2 decimals'); END;

CREATE TRIGGER money_guard_reservations BEFORE INSERT ON budget_reservations
WHEN NEW.amount IS NULL OR NEW.amount < 0 OR NEW.amount > 10000000 OR ABS(NEW.amount * 100 - ROUND(NEW.amount * 100)) > 0.000001
BEGIN SELECT RAISE(ABORT, 'money amounts must be 0..10,000,000 with at most 2 decimals'); END;

CREATE TRIGGER money_guard_allocations BEFORE INSERT ON budget_allocations
WHEN NEW.amount IS NULL OR NEW.amount < 0 OR NEW.amount > 10000000 OR ABS(NEW.amount * 100 - ROUND(NEW.amount * 100)) > 0.000001
BEGIN SELECT RAISE(ABORT, 'money amounts must be 0..10,000,000 with at most 2 decimals'); END;

CREATE TRIGGER money_guard_limits BEFORE INSERT ON budget_category_limits
WHEN NEW.amount IS NULL OR NEW.amount < 0 OR NEW.amount > 10000000 OR ABS(NEW.amount * 100 - ROUND(NEW.amount * 100)) > 0.000001
BEGIN SELECT RAISE(ABORT, 'money amounts must be 0..10,000,000 with at most 2 decimals'); END;

CREATE TRIGGER money_guard_approvals BEFORE INSERT ON approvals
WHEN NEW.max_amount IS NOT NULL AND (NEW.max_amount < 0 OR NEW.max_amount > 10000000
     OR ABS(NEW.max_amount * 100 - ROUND(NEW.max_amount * 100)) > 0.000001)
BEGIN SELECT RAISE(ABORT, 'money amounts must be 0..10,000,000 with at most 2 decimals'); END;
