-- Phase 3: task comments/deliverables/archive, workflow versions and parameters, scheduler decisions
ALTER TABLE tasks ADD COLUMN archived_at TEXT;
ALTER TABLE tasks ADD COLUMN archived_by TEXT;

CREATE TABLE task_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    author TEXT NOT NULL,
    author_type TEXT NOT NULL CHECK (author_type IN ('user','agent','system')),
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_task_comments_task ON task_comments(task_id, id);
CREATE TRIGGER task_comments_no_update BEFORE UPDATE ON task_comments
BEGIN SELECT RAISE(ABORT, 'task comments are append-only'); END;
CREATE TRIGGER task_comments_no_delete BEFORE DELETE ON task_comments
BEGIN SELECT RAISE(ABORT, 'task comments are append-only'); END;

CREATE TABLE task_deliverables (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    name TEXT NOT NULL,
    ref TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'document',
    added_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (task_id, name)
);

ALTER TABLE workflow_runs ADD COLUMN parameters TEXT NOT NULL DEFAULT '{}';
ALTER TABLE workflow_runs ADD COLUMN workflow_version TEXT NOT NULL DEFAULT '';

CREATE TABLE workflow_definitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_id TEXT NOT NULL,
    version TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    definition TEXT NOT NULL,
    registered_at TEXT NOT NULL,
    UNIQUE (workflow_id, version, content_hash)
);
CREATE TRIGGER workflow_definitions_no_update BEFORE UPDATE ON workflow_definitions
BEGIN SELECT RAISE(ABORT, 'workflow definition versions are append-only'); END;

CREATE TABLE scheduler_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    project_id INTEGER REFERENCES projects(id),
    task_id INTEGER REFERENCES tasks(id),
    decision TEXT NOT NULL CHECK (decision IN ('eligible','ineligible','scheduled','skipped','failed')),
    reason TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_scheduler_task ON scheduler_decisions(task_id, id);
CREATE TRIGGER scheduler_decisions_no_update BEFORE UPDATE ON scheduler_decisions
BEGIN SELECT RAISE(ABORT, 'scheduler decisions are append-only'); END;
CREATE TRIGGER scheduler_decisions_no_delete BEFORE DELETE ON scheduler_decisions
BEGIN SELECT RAISE(ABORT, 'scheduler decisions are append-only'); END;
