-- migration: foreign_keys=off
-- Phase 4: extensible approval/expense categories (table rebuild), risk + evidence on approvals,
-- immutable approval records, reservations (commitments), category limits, audit project/result.
-- The runner disables foreign keys for this file, and refuses to commit if foreign_key_check finds violations.

-- triggers on OTHER tables that mention `approvals` must be dropped before the table is replaced
DROP TRIGGER IF EXISTS tasks_gate_approval_valid;

-- ===== approvals: drop the category CHECK (validated in code), add risk/evidence/required_permission =====
CREATE TABLE approvals_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    category TEXT NOT NULL,
    subject TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    task_id INTEGER REFERENCES tasks(id),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','expired')),
    requested_by TEXT NOT NULL,
    decided_by TEXT,
    decision_note TEXT NOT NULL DEFAULT '',
    consumed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    decided_at TEXT,
    project_id INTEGER REFERENCES projects(id),
    max_amount REAL,
    currency TEXT,
    revoked_at TEXT,
    revoked_by TEXT,
    revocation_reason TEXT NOT NULL DEFAULT '',
    risk TEXT NOT NULL DEFAULT 'medium' CHECK (risk IN ('low','medium','high','critical')),
    evidence TEXT NOT NULL DEFAULT '[]',
    required_permission TEXT NOT NULL DEFAULT 'approve_requests'
);
INSERT INTO approvals_new (id, uid, category, subject, details, task_id, status, requested_by, decided_by,
    decision_note, consumed, created_at, expires_at, decided_at, project_id, max_amount, currency,
    revoked_at, revoked_by, revocation_reason, risk)
SELECT id, uid, category, subject, details, task_id, status, requested_by, decided_by,
    decision_note, consumed, created_at, expires_at, decided_at, project_id, max_amount, currency,
    revoked_at, revoked_by, revocation_reason,
    CASE category WHEN 'external_publish' THEN 'critical' WHEN 'production_release' THEN 'critical'
                  WHEN 'destructive_op' THEN 'high' WHEN 'protected_git_operation' THEN 'high'
                  ELSE 'medium' END
FROM approvals;
DROP TABLE approvals;
ALTER TABLE approvals_new RENAME TO approvals;
CREATE INDEX idx_approvals_status ON approvals(status);

CREATE TRIGGER approvals_insert_pending BEFORE INSERT ON approvals
WHEN NEW.status <> 'pending'
BEGIN SELECT RAISE(ABORT, 'approvals must be created pending'); END;

CREATE TRIGGER approvals_decider_guard BEFORE UPDATE OF status ON approvals
WHEN NEW.status = 'approved' AND OLD.status <> 'approved'
 AND (NEW.decided_by IS NULL OR LOWER(NEW.decided_by) NOT IN
      (SELECT LOWER(name) FROM operators WHERE active = 1 AND role IN ('owner','approver')))
BEGIN SELECT RAISE(ABORT, 'an approval can only be granted by an active authorized operator'); END;

-- immutability: the request is frozen; a decision happens once; nothing is ever deleted
CREATE TRIGGER approvals_request_is_immutable
BEFORE UPDATE OF uid, category, subject, details, task_id, requested_by, created_at, expires_at,
                 project_id, max_amount, currency, risk, evidence, required_permission ON approvals
BEGIN SELECT RAISE(ABORT, 'an approval request is immutable once created'); END;
CREATE TRIGGER approvals_decision_is_final BEFORE UPDATE OF status ON approvals
WHEN OLD.status <> 'pending' AND NEW.status <> OLD.status
BEGIN SELECT RAISE(ABORT, 'an approval decision is final'); END;
CREATE TRIGGER approvals_decider_is_final BEFORE UPDATE OF decided_by, decided_at, decision_note ON approvals
WHEN OLD.decided_by IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'the recorded decision cannot be altered'); END;
CREATE TRIGGER approvals_no_delete BEFORE DELETE ON approvals
BEGIN SELECT RAISE(ABORT, 'approval records cannot be deleted'); END;

CREATE TRIGGER tasks_gate_approval_valid BEFORE UPDATE OF gate_approval_id ON tasks
WHEN NEW.gate_approval_id IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM approvals a WHERE a.id = NEW.gate_approval_id AND a.status = 'approved'
                 AND a.consumed = 1 AND a.revoked_at IS NULL AND a.category = NEW.approval_category)
BEGIN SELECT RAISE(ABORT, 'gate_approval_id must reference a valid, consumed approval of the right category'); END;

-- ===== budget_entries: drop the category CHECK, add reservation link; ledger stays append-only =====
CREATE TABLE budget_entries_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    task_id INTEGER REFERENCES tasks(id),
    kind TEXT NOT NULL CHECK (kind IN ('planned','actual')),
    category TEXT NOT NULL DEFAULT 'other',
    amount REAL NOT NULL CHECK (amount >= 0),
    description TEXT NOT NULL DEFAULT '',
    approval_id INTEGER REFERENCES approvals(id),
    created_at TEXT NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    reference TEXT,
    recorded_by TEXT NOT NULL DEFAULT '',
    reservation_id INTEGER
);
INSERT INTO budget_entries_new (id, project_id, task_id, kind, category, amount, description, approval_id,
    created_at, currency, reference, recorded_by)
SELECT id, project_id, task_id, kind, category, amount, description, approval_id,
    created_at, currency, reference, recorded_by FROM budget_entries;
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
WHEN NEW.kind = 'actual' AND (NEW.amount <= 0 OR NEW.approval_id IS NULL OR NEW.reference IS NULL)
BEGIN SELECT RAISE(ABORT, 'actual expenditure needs a positive amount, an approval and a reference'); END;

-- ===== reservations (approved commitments) and category limits =====
CREATE TABLE budget_reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    category TEXT NOT NULL,
    amount REAL NOT NULL CHECK (amount > 0),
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
CREATE INDEX idx_reservations_project ON budget_reservations(project_id, status);
CREATE TRIGGER budget_reservations_core_immutable
BEFORE UPDATE OF project_id, category, amount, currency, reference, approval_id, reserved_by, created_at
ON budget_reservations
BEGIN SELECT RAISE(ABORT, 'a reservation cannot be altered; release it and create a new one'); END;
CREATE TRIGGER budget_reservations_closed_is_final BEFORE UPDATE OF status ON budget_reservations
WHEN OLD.status <> 'active'
BEGIN SELECT RAISE(ABORT, 'a closed reservation cannot be reopened'); END;
CREATE TRIGGER budget_reservations_no_delete BEFORE DELETE ON budget_reservations
BEGIN SELECT RAISE(ABORT, 'reservations cannot be deleted'); END;

CREATE TABLE budget_category_limits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    category TEXT NOT NULL,
    amount REAL NOT NULL CHECK (amount >= 0),
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    set_by TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_category_limits ON budget_category_limits(project_id, category, id);
CREATE TRIGGER budget_limits_no_update BEFORE UPDATE ON budget_category_limits
BEGIN SELECT RAISE(ABORT, 'category limit history is append-only'); END;
CREATE TRIGGER budget_limits_no_delete BEFORE DELETE ON budget_category_limits
BEGIN SELECT RAISE(ABORT, 'category limit history is append-only'); END;

-- ===== audit: project + result =====
ALTER TABLE audit_log ADD COLUMN project_id INTEGER;
ALTER TABLE audit_log ADD COLUMN result TEXT NOT NULL DEFAULT 'success';
CREATE INDEX idx_audit_project ON audit_log(project_id, at);
