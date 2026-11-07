-- Unity integration records (evidence-based; nothing here implies a build ran by itself)
CREATE TABLE unity_builds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    version TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT 'StandaloneWindows64',
    status TEXT NOT NULL CHECK (status IN ('planned','failed','succeeded')),
    evidence_path TEXT NOT NULL DEFAULT '',
    recorded_by TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE unity_test_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    source_file TEXT NOT NULL,
    total INTEGER NOT NULL DEFAULT 0,
    passed INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    ingested_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);
