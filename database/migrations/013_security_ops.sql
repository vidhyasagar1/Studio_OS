-- Phase 9: audit tamper evidence and correlation, persisted operator session registry, security indexes.
-- The audit table stays append-only (existing triggers); the new columns are written once, at insert time.
ALTER TABLE audit_log ADD COLUMN correlation_id TEXT NOT NULL DEFAULT '';
ALTER TABLE audit_log ADD COLUMN prev_hash TEXT NOT NULL DEFAULT '';
ALTER TABLE audit_log ADD COLUMN row_hash TEXT NOT NULL DEFAULT '';
CREATE INDEX idx_audit_actor ON audit_log(actor, at);
CREATE INDEX idx_audit_action ON audit_log(action, at);
CREATE INDEX idx_audit_result ON audit_log(result, at);

CREATE TABLE operator_sessions (
    session_id TEXT PRIMARY KEY,
    operator TEXT NOT NULL,
    role TEXT NOT NULL,
    issued_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    revoked_by TEXT,
    revoke_reason TEXT
);
CREATE INDEX idx_sessions_operator ON operator_sessions(operator, expires_at);

CREATE TRIGGER sessions_no_delete BEFORE DELETE ON operator_sessions
BEGIN SELECT RAISE(ABORT, 'sessions are retained for the audit trail'); END;
CREATE TRIGGER sessions_identity_immutable BEFORE UPDATE OF session_id, operator, role, issued_at, expires_at ON operator_sessions
BEGIN SELECT RAISE(ABORT, 'session identity is immutable'); END;
CREATE TRIGGER sessions_revoke_once BEFORE UPDATE ON operator_sessions WHEN OLD.revoked_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'a revoked session cannot change'); END;
