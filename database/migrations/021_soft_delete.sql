-- Governed deletion (owner/admin-initiated, audited). Append-only history (financial ledger, approvals, memory versions, comments,
-- scheduler decisions, audit log) can never be deleted by design (database triggers), so a project or task that such history still
-- references is TOMBSTONED instead of removed: its content is scrubbed, it disappears from every view, and the history stays intact.
-- A project or task with no remaining references is deleted outright.
ALTER TABLE projects ADD COLUMN deleted_at TEXT;
ALTER TABLE projects ADD COLUMN deleted_by TEXT;
ALTER TABLE tasks ADD COLUMN deleted_at TEXT;
ALTER TABLE tasks ADD COLUMN deleted_by TEXT;
