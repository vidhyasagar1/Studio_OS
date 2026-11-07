-- Phase 9: project-level provider permissions. An EXTERNAL provider (one that sends data off this machine) can only be used for a
-- project that a project admin explicitly granted it to; this is in addition to the owner-approved activation, which still always
-- refuses while no reviewed client exists. Local providers need no grant. Grants are history: revoking sets revoked_at once.
CREATE TABLE project_provider_permissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    provider TEXT NOT NULL,
    granted_by TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    revoked_at TEXT,
    revoked_by TEXT
);
CREATE UNIQUE INDEX idx_provider_permission_active ON project_provider_permissions(project_id, provider) WHERE revoked_at IS NULL;
CREATE TRIGGER provider_permission_no_delete BEFORE DELETE ON project_provider_permissions
BEGIN SELECT RAISE(ABORT, 'provider permissions are retained for the audit trail'); END;
CREATE TRIGGER provider_permission_immutable BEFORE UPDATE OF project_id, provider, granted_by, granted_at, reason ON project_provider_permissions
BEGIN SELECT RAISE(ABORT, 'a provider permission can only be revoked'); END;
CREATE TRIGGER provider_permission_revoke_once BEFORE UPDATE ON project_provider_permissions WHEN OLD.revoked_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'a revoked permission cannot change'); END;
