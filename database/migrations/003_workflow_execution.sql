-- Workflow runs, stage mapping, event history, and execution records
CREATE TABLE workflow_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    workflow_id TEXT NOT NULL,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    status TEXT NOT NULL DEFAULT 'initialized' CHECK (status IN
        ('initialized','running','paused','completed','failed','cancelled')),
    mode TEXT NOT NULL DEFAULT 'planning_only' CHECK (mode IN ('planning_only','manual_execution')),
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE workflow_run_stages (
    run_id INTEGER NOT NULL REFERENCES workflow_runs(id),
    stage_id TEXT NOT NULL,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    attempts INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 2,
    PRIMARY KEY (run_id, stage_id)
);

CREATE TABLE workflow_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES workflow_runs(id),
    at TEXT NOT NULL,
    event TEXT NOT NULL,
    stage_id TEXT,
    actor TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX idx_wf_events_run ON workflow_events(run_id);

-- Distinguishes: scheduled / executed / AI execution completed / verified
CREATE TABLE executions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    agent_id TEXT NOT NULL REFERENCES agents(id),
    provider TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN
        ('scheduled','awaiting_human','executed','failed','timed_out')),
    ai_executed INTEGER NOT NULL DEFAULT 0,
    prompt TEXT NOT NULL DEFAULT '',
    output TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    usage TEXT NOT NULL DEFAULT '{}',
    scheduled_by TEXT NOT NULL,
    attested_by TEXT,
    verified INTEGER NOT NULL DEFAULT 0,
    verified_by TEXT,
    verification_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    finished_at TEXT,
    verified_at TEXT
);
CREATE INDEX idx_exec_task ON executions(task_id);
