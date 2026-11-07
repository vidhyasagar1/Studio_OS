-- Per-project membership. 'open' = legacy behaviour (any operator with the global permission); 'members' = explicit
-- membership required. Existing projects stay 'open' until an owner switches them; projects created through the product
-- (ProjectService.create_project) start in 'members' mode with the creator as project owner.
ALTER TABLE projects ADD COLUMN access_mode TEXT NOT NULL DEFAULT 'open' CHECK (access_mode IN ('open','members'));

CREATE TABLE project_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    operator TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('owner','admin','operator','reviewer','viewer')),
    added_by TEXT NOT NULL,
    added_at TEXT NOT NULL,
    UNIQUE (project_id, operator)
);
CREATE INDEX idx_project_members_operator ON project_members(operator);

CREATE TABLE project_member_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    operator TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('added','role_changed','removed','access_mode_changed')),
    role_from TEXT,
    role_to TEXT,
    actor TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE TRIGGER project_member_events_no_update BEFORE UPDATE ON project_member_events
BEGIN SELECT RAISE(ABORT, 'membership history is append-only'); END;
CREATE TRIGGER project_member_events_no_delete BEFORE DELETE ON project_member_events
BEGIN SELECT RAISE(ABORT, 'membership history is append-only'); END;
