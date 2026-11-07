-- Phases 6-8: project profile, Unity registry/assets/runs, deliverables, quality gates, release plans, recovery
ALTER TABLE projects ADD COLUMN genre TEXT NOT NULL DEFAULT '';
ALTER TABLE projects ADD COLUMN platform TEXT NOT NULL DEFAULT 'PC (Steam)';
ALTER TABLE projects ADD COLUMN engine TEXT NOT NULL DEFAULT 'Unity 2022.3 LTS';
ALTER TABLE projects ADD COLUMN production_stage TEXT NOT NULL DEFAULT 'research';
ALTER TABLE projects ADD COLUMN execution_mode TEXT NOT NULL DEFAULT 'supervised'
    CHECK (execution_mode IN ('planning_only','supervised','bounded_local'));

CREATE TABLE project_milestones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    name TEXT NOT NULL,
    due_date TEXT,
    status TEXT NOT NULL DEFAULT 'planned' CHECK (status IN ('planned','in_progress','done','missed')),
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (project_id, name)
);

CREATE TABLE unity_projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL UNIQUE REFERENCES projects(id),
    path TEXT NOT NULL UNIQUE,
    editor_version TEXT NOT NULL DEFAULT 'unknown',
    status TEXT NOT NULL DEFAULT 'registered' CHECK (status IN ('registered','valid','invalid','missing')),
    owner TEXT NOT NULL,
    health TEXT NOT NULL DEFAULT 'unknown' CHECK (health IN ('unknown','ok','warning','error')),
    health_detail TEXT NOT NULL DEFAULT '',
    inspection TEXT NOT NULL DEFAULT '{}',
    registered_at TEXT NOT NULL,
    last_inspected_at TEXT
);

CREATE TABLE project_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    name TEXT NOT NULL,
    asset_type TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    version TEXT NOT NULL DEFAULT '1',
    status TEXT NOT NULL DEFAULT 'planned' CHECK (status IN
        ('planned','requested','in_production','imported','reviewed','approved','rejected')),
    review_state TEXT NOT NULL DEFAULT 'none' CHECK (review_state IN ('none','pending','approved','rejected')),
    tasks TEXT NOT NULL DEFAULT '[]',
    usage_refs TEXT NOT NULL DEFAULT '[]',
    file_verified INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (project_id, name)
);

CREATE TABLE unity_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    kind TEXT NOT NULL CHECK (kind IN ('build','test')),
    unity_version TEXT NOT NULL DEFAULT '',
    build_target TEXT NOT NULL DEFAULT '',
    configuration TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN
        ('running','succeeded','failed','timed_out','evidence_missing','cancelled')),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    exit_code INTEGER,
    output_path TEXT NOT NULL DEFAULT '',
    log_path TEXT NOT NULL DEFAULT '',
    test_total INTEGER, test_passed INTEGER, test_failed INTEGER,
    errors INTEGER NOT NULL DEFAULT 0,
    warnings INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '',
    requested_by TEXT NOT NULL,
    task_id INTEGER REFERENCES tasks(id)
);
CREATE INDEX idx_unity_runs_project ON unity_runs(project_id, id);

-- A finished run is evidence: it can never be edited, and a run can only leave 'running' once.
CREATE TRIGGER unity_runs_finished_immutable BEFORE UPDATE ON unity_runs
WHEN OLD.status != 'running'
BEGIN SELECT RAISE(ABORT, 'finished Unity runs are immutable evidence'); END;
CREATE TRIGGER unity_runs_no_delete BEFORE DELETE ON unity_runs
BEGIN SELECT RAISE(ABORT, 'Unity runs cannot be deleted'); END;

CREATE TABLE deliverables (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    task_id INTEGER REFERENCES tasks(id),
    agent_id TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','in_review','revision','approved','rejected')),
    current_version INTEGER NOT NULL DEFAULT 1,
    approved_version INTEGER,
    approval_id INTEGER REFERENCES approvals(id),
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (project_id, type, title)
);
CREATE TABLE deliverable_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deliverable_id INTEGER NOT NULL REFERENCES deliverables(id),
    version INTEGER NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL,
    author TEXT NOT NULL,
    author_type TEXT NOT NULL CHECK (author_type IN ('user','agent','system')),
    created_at TEXT NOT NULL,
    UNIQUE (deliverable_id, version)
);
CREATE TABLE deliverable_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deliverable_id INTEGER NOT NULL REFERENCES deliverables(id),
    version INTEGER NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('submitted','approved','revision_requested','rejected')),
    reviewer TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TRIGGER deliverable_versions_no_update BEFORE UPDATE ON deliverable_versions
BEGIN SELECT RAISE(ABORT, 'deliverable versions are immutable'); END;
CREATE TRIGGER deliverable_versions_no_delete BEFORE DELETE ON deliverable_versions
BEGIN SELECT RAISE(ABORT, 'deliverable versions are immutable'); END;
CREATE TRIGGER deliverable_reviews_no_update BEFORE UPDATE ON deliverable_reviews
BEGIN SELECT RAISE(ABORT, 'deliverable review history is append-only'); END;
CREATE TRIGGER deliverable_reviews_no_delete BEFORE DELETE ON deliverable_reviews
BEGIN SELECT RAISE(ABORT, 'deliverable review history is append-only'); END;
-- An approved deliverable cannot be silently rewritten or un-approved.
CREATE TRIGGER deliverables_approved_frozen BEFORE UPDATE ON deliverables
WHEN OLD.status = 'approved' AND (NEW.current_version != OLD.current_version OR NEW.title != OLD.title
     OR NEW.type != OLD.type OR (NEW.status NOT IN ('approved') AND NEW.status != 'revision'))
BEGIN SELECT RAISE(ABORT, 'an approved deliverable cannot be replaced silently; request a revision'); END;

CREATE TABLE quality_gates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    gate_type TEXT NOT NULL,
    criteria TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','passed','failed')),
    results TEXT NOT NULL DEFAULT '[]',
    evaluated_by TEXT,
    evaluated_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (project_id, gate_type)
);

CREATE TABLE release_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    version TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN
        ('draft','candidate','approved_for_publish','rejected')),
    checklist TEXT NOT NULL DEFAULT '{}',
    build_run_id INTEGER REFERENCES unity_runs(id),
    approval_id INTEGER REFERENCES approvals(id),
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (project_id, version)
);

CREATE TABLE task_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    classification TEXT NOT NULL CHECK (classification IN ('transient','permanent','policy','unknown')),
    message TEXT NOT NULL,
    idempotent INTEGER NOT NULL DEFAULT 1,
    at TEXT NOT NULL
);
CREATE TABLE checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    task_id INTEGER REFERENCES tasks(id),
    label TEXT NOT NULL,
    data TEXT NOT NULL DEFAULT '{}',
    at TEXT NOT NULL
);
CREATE TRIGGER task_failures_no_update BEFORE UPDATE ON task_failures
BEGIN SELECT RAISE(ABORT, 'failure records are append-only'); END;
CREATE TRIGGER checkpoints_no_update BEFORE UPDATE ON checkpoints
BEGIN SELECT RAISE(ABORT, 'checkpoints are append-only'); END;
