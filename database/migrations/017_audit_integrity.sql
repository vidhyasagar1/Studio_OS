-- WP3: audit integrity. (1) the historical boundary: rows written before the hash chain existed (migration 013) are preserved
-- unchanged and never given fabricated hashes; (2) checkpoints so that truncation of the newest rows can be detected; (3) from now on
-- the database itself refuses an audit row without a hash.
CREATE TABLE audit_chain_boundary (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    legacy_last_id INTEGER NOT NULL,
    legacy_count INTEGER NOT NULL,
    recorded_at TEXT NOT NULL,
    note TEXT NOT NULL
);
INSERT INTO audit_chain_boundary (id, legacy_last_id, legacy_count, recorded_at, note)
SELECT 1, IFNULL(MAX(id), 0), COUNT(*), strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
       'rows up to legacy_last_id were written before the hash chain (migration 013): preserved unchanged, not hashed, not verifiable'
FROM audit_log WHERE row_hash = '';
CREATE TRIGGER audit_chain_boundary_no_update BEFORE UPDATE ON audit_chain_boundary
BEGIN SELECT RAISE(ABORT, 'the audit chain boundary is permanent'); END;
CREATE TRIGGER audit_chain_boundary_no_delete BEFORE DELETE ON audit_chain_boundary
BEGIN SELECT RAISE(ABORT, 'the audit chain boundary is permanent'); END;

CREATE TABLE audit_checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    last_event_id INTEGER NOT NULL CHECK (last_event_id >= 0),
    chain_hash TEXT NOT NULL,
    hashed_count INTEGER NOT NULL CHECK (hashed_count >= 0),
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('auto', 'manual', 'backup', 'export')),
    hmac TEXT NOT NULL DEFAULT ''
);
CREATE TRIGGER audit_checkpoints_no_update BEFORE UPDATE ON audit_checkpoints
BEGIN SELECT RAISE(ABORT, 'audit checkpoints are append-only'); END;
CREATE TRIGGER audit_checkpoints_no_delete BEFORE DELETE ON audit_checkpoints
BEGIN SELECT RAISE(ABORT, 'audit checkpoints are append-only'); END;

CREATE TRIGGER audit_log_require_hash BEFORE INSERT ON audit_log WHEN NEW.row_hash = ''
BEGIN SELECT RAISE(ABORT, 'audit rows must carry a chain hash (write through AuditManager.log)'); END;
