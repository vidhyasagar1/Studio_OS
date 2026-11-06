-- Governance: approvals and budget
CREATE TABLE approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    category TEXT NOT NULL CHECK (category IN ('purchase','paid_subscription','external_publish',
        'destructive_op','production_release','protected_git_operation')),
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
    decided_at TEXT
);
CREATE INDEX idx_approvals_status ON approvals(status);

CREATE TABLE budget_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    task_id INTEGER REFERENCES tasks(id),
    kind TEXT NOT NULL CHECK (kind IN ('planned','actual')),
    category TEXT NOT NULL DEFAULT 'other' CHECK (category IN ('subscription','api','asset','service','other')),
    amount REAL NOT NULL CHECK (amount >= 0),
    description TEXT NOT NULL DEFAULT '',
    approval_id INTEGER REFERENCES approvals(id),
    created_at TEXT NOT NULL
);
CREATE INDEX idx_budget_project ON budget_entries(project_id, kind);
