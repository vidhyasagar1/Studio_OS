-- Phase 2: agent lifecycle, definition versions, agent-to-agent messages, richer execution contract
ALTER TABLE agents ADD COLUMN lifecycle_state TEXT NOT NULL DEFAULT 'registered'
    CHECK (lifecycle_state IN ('registered','ready','busy','paused','disabled','error'));
ALTER TABLE agents ADD COLUMN health TEXT NOT NULL DEFAULT 'unknown';
ALTER TABLE agents ADD COLUMN last_error TEXT NOT NULL DEFAULT '';
UPDATE agents SET lifecycle_state = CASE status WHEN 'active' THEN 'ready' ELSE 'disabled' END;

CREATE TABLE agent_lifecycle_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agents(id),
    from_state TEXT,
    to_state TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL
);
CREATE INDEX idx_agent_lifecycle_agent ON agent_lifecycle_events(agent_id, id);

CREATE TABLE agent_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agents(id),
    version TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    definition TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    at TEXT NOT NULL,
    UNIQUE (agent_id, version, content_hash)
);

CREATE TABLE agent_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    correlation_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('request','response','delegation','status','error')),
    from_agent TEXT NOT NULL REFERENCES agents(id),
    to_agent TEXT NOT NULL REFERENCES agents(id),
    project_id INTEGER REFERENCES projects(id),
    task_id INTEGER REFERENCES tasks(id),
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    context_refs TEXT NOT NULL DEFAULT '[]',
    deliverable_refs TEXT NOT NULL DEFAULT '[]',
    in_reply_to INTEGER REFERENCES agent_messages(id),
    created_task_id INTEGER REFERENCES tasks(id),
    created_at TEXT NOT NULL
);
CREATE INDEX idx_agent_messages_to ON agent_messages(to_agent, id);
CREATE INDEX idx_agent_messages_corr ON agent_messages(correlation_id);

CREATE TRIGGER agent_lifecycle_no_update BEFORE UPDATE ON agent_lifecycle_events
BEGIN SELECT RAISE(ABORT, 'lifecycle history is append-only'); END;
CREATE TRIGGER agent_lifecycle_no_delete BEFORE DELETE ON agent_lifecycle_events
BEGIN SELECT RAISE(ABORT, 'lifecycle history is append-only'); END;
CREATE TRIGGER agent_versions_no_update BEFORE UPDATE ON agent_versions
BEGIN SELECT RAISE(ABORT, 'agent version history is append-only'); END;
CREATE TRIGGER agent_versions_no_delete BEFORE DELETE ON agent_versions
BEGIN SELECT RAISE(ABORT, 'agent version history is append-only'); END;
CREATE TRIGGER agent_messages_no_update BEFORE UPDATE ON agent_messages
BEGIN SELECT RAISE(ABORT, 'agent communication records are append-only'); END;
CREATE TRIGGER agent_messages_no_delete BEFORE DELETE ON agent_messages
BEGIN SELECT RAISE(ABORT, 'agent communication records are append-only'); END;

ALTER TABLE executions ADD COLUMN project_id INTEGER REFERENCES projects(id);
ALTER TABLE executions ADD COLUMN prompt_version TEXT NOT NULL DEFAULT '';
ALTER TABLE executions ADD COLUMN output_ref TEXT NOT NULL DEFAULT '';
ALTER TABLE executions ADD COLUMN context TEXT NOT NULL DEFAULT '{}';
ALTER TABLE executions ADD COLUMN validation TEXT NOT NULL DEFAULT '{}';
UPDATE executions SET project_id = (SELECT project_id FROM tasks WHERE tasks.id = executions.task_id);
