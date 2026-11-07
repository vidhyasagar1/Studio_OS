-- Phase 1.1 governance hardening: operators/identity, protected approval gates,
-- append-only financial records, revocable approvals, memory-version immutability.

-- ===== Identity: authorized human operators (scrypt-hashed passphrases) ==========
CREATE TABLE operators (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    role TEXT NOT NULL CHECK (role IN ('owner','approver','operator','viewer')),
    kdf TEXT NOT NULL,
    salt BLOB NOT NULL,
    pw_hash BLOB NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_login TEXT
);

ALTER TABLE audit_log ADD COLUMN actor_verified INTEGER NOT NULL DEFAULT 0;

-- ===== Approvals: scope to a project/amount, revocation, DB-level decider check ===
ALTER TABLE approvals ADD COLUMN project_id INTEGER REFERENCES projects(id);
ALTER TABLE approvals ADD COLUMN max_amount REAL;
ALTER TABLE approvals ADD COLUMN currency TEXT;
ALTER TABLE approvals ADD COLUMN revoked_at TEXT;
ALTER TABLE approvals ADD COLUMN revoked_by TEXT;
ALTER TABLE approvals ADD COLUMN revocation_reason TEXT NOT NULL DEFAULT '';

CREATE TRIGGER approvals_insert_pending BEFORE INSERT ON approvals
WHEN NEW.status <> 'pending'
BEGIN SELECT RAISE(ABORT, 'approvals must be created pending'); END;

CREATE TRIGGER approvals_decider_guard BEFORE UPDATE OF status ON approvals
WHEN NEW.status = 'approved' AND OLD.status <> 'approved'
 AND (NEW.decided_by IS NULL OR LOWER(NEW.decided_by) NOT IN
      (SELECT LOWER(name) FROM operators WHERE active = 1 AND role IN ('owner','approver')))
BEGIN SELECT RAISE(ABORT, 'an approval can only be granted by an active authorized operator'); END;

-- ===== Tasks: approval gate cannot be altered or skipped outside the governed path ==
ALTER TABLE tasks ADD COLUMN gate_approval_id INTEGER REFERENCES approvals(id);

CREATE TABLE governance_unlock (task_id INTEGER PRIMARY KEY);   -- marker used only by set_approval_requirement()

CREATE TRIGGER tasks_gate_guard BEFORE UPDATE OF approval_category ON tasks
WHEN IFNULL(OLD.approval_category, '') <> IFNULL(NEW.approval_category, '')
 AND NOT EXISTS (SELECT 1 FROM governance_unlock WHERE task_id = OLD.id)
BEGIN SELECT RAISE(ABORT, 'approval_category is protected; use the governed approval-requirement operation'); END;

CREATE TRIGGER tasks_gate_approval_valid BEFORE UPDATE OF gate_approval_id ON tasks
WHEN NEW.gate_approval_id IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM approvals a WHERE a.id = NEW.gate_approval_id AND a.status = 'approved'
                 AND a.consumed = 1 AND a.revoked_at IS NULL AND a.category = NEW.approval_category)
BEGIN SELECT RAISE(ABORT, 'gate_approval_id must reference a valid, consumed approval of the right category'); END;

CREATE TRIGGER tasks_start_requires_gate BEFORE UPDATE OF status ON tasks
WHEN NEW.status = 'in_progress' AND OLD.status <> 'in_progress'
 AND NEW.approval_category IS NOT NULL AND NEW.gate_approval_id IS NULL
BEGIN SELECT RAISE(ABORT, 'a gated task cannot start without a satisfied approval'); END;

-- ===== Finance: allocations, rejections, non-financial usage, immutable ledger =====
CREATE TABLE budget_allocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    amount REAL NOT NULL CHECK (amount >= 0),
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    approved_by TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE budget_rejections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER,
    amount REAL,
    currency TEXT,
    category TEXT,
    reference TEXT,
    reason TEXT NOT NULL,
    attempted_by TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE TABLE usage_records (                       -- non-financial: time, free-tier calls, quotas
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    task_id INTEGER REFERENCES tasks(id),
    kind TEXT NOT NULL,
    quantity REAL NOT NULL CHECK (quantity >= 0),
    unit TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    recorded_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

ALTER TABLE budget_entries ADD COLUMN currency TEXT NOT NULL DEFAULT 'USD';
ALTER TABLE budget_entries ADD COLUMN reference TEXT;
ALTER TABLE budget_entries ADD COLUMN recorded_by TEXT NOT NULL DEFAULT '';
CREATE UNIQUE INDEX idx_budget_actual_reference ON budget_entries (project_id, reference)
    WHERE kind = 'actual' AND reference IS NOT NULL;

CREATE TRIGGER budget_entries_no_update BEFORE UPDATE ON budget_entries
BEGIN SELECT RAISE(ABORT, 'financial records are append-only'); END;
CREATE TRIGGER budget_entries_no_delete BEFORE DELETE ON budget_entries
BEGIN SELECT RAISE(ABORT, 'financial records are append-only'); END;
CREATE TRIGGER budget_actual_requires_authorization BEFORE INSERT ON budget_entries
WHEN NEW.kind = 'actual' AND (NEW.amount <= 0 OR NEW.approval_id IS NULL OR NEW.reference IS NULL)
BEGIN SELECT RAISE(ABORT, 'actual expenditure needs a positive amount, an approval and a reference'); END;

CREATE TRIGGER budget_allocations_no_update BEFORE UPDATE ON budget_allocations
BEGIN SELECT RAISE(ABORT, 'budget allocations are append-only'); END;
CREATE TRIGGER budget_allocations_no_delete BEFORE DELETE ON budget_allocations
BEGIN SELECT RAISE(ABORT, 'budget allocations are append-only'); END;
CREATE TRIGGER budget_rejections_no_update BEFORE UPDATE ON budget_rejections
BEGIN SELECT RAISE(ABORT, 'rejection records are append-only'); END;
CREATE TRIGGER budget_rejections_no_delete BEFORE DELETE ON budget_rejections
BEGIN SELECT RAISE(ABORT, 'rejection records are append-only'); END;

CREATE TRIGGER projects_budget_guard BEFORE UPDATE OF approved_budget ON projects
WHEN IFNULL(NEW.approved_budget, -1) <> IFNULL(OLD.approved_budget, -1)
 AND IFNULL(NEW.approved_budget, -1) <> IFNULL(
     (SELECT amount FROM budget_allocations WHERE project_id = NEW.id ORDER BY id DESC LIMIT 1), -1)
BEGIN SELECT RAISE(ABORT, 'approved_budget can only change through a recorded allocation'); END;

-- ===== Memory: version history is immutable =====================================
CREATE TRIGGER memory_versions_no_update BEFORE UPDATE ON memory_versions
BEGIN SELECT RAISE(ABORT, 'memory version history is append-only'); END;
CREATE TRIGGER memory_versions_no_delete BEFORE DELETE ON memory_versions
BEGIN SELECT RAISE(ABORT, 'memory version history is append-only'); END;
