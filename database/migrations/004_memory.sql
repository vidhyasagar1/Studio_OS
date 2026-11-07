-- Studio / project / agent memory with version history and provenance
CREATE TABLE memory_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL CHECK (scope IN ('studio','project','agent')),
    project_id INTEGER REFERENCES projects(id),
    agent_id TEXT REFERENCES agents(id),
    category TEXT NOT NULL,
    key TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    version INTEGER NOT NULL DEFAULT 1,
    trust TEXT NOT NULL DEFAULT 'human' CHECK (trust IN ('human','system','ai_unverified')),
    provenance TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK ((scope = 'studio'  AND project_id IS NULL AND agent_id IS NULL) OR
           (scope = 'project' AND project_id IS NOT NULL AND agent_id IS NULL) OR
           (scope = 'agent'   AND agent_id IS NOT NULL))
);
CREATE UNIQUE INDEX idx_memory_unique ON memory_entries
    (scope, IFNULL(project_id, 0), IFNULL(agent_id, ''), category, key);

CREATE TABLE memory_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id INTEGER NOT NULL REFERENCES memory_entries(id),
    version INTEGER NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    provenance TEXT NOT NULL DEFAULT '{}',
    at TEXT NOT NULL,
    UNIQUE (entry_id, version)
);
