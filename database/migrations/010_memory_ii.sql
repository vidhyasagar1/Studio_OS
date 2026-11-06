-- Phase 5: verification statuses, review/expiry, related work, persisted conflicts, full-text search
ALTER TABLE memory_entries ADD COLUMN verification_status TEXT NOT NULL DEFAULT 'unverified'
    CHECK (verification_status IN ('unverified','agent_generated','human_reviewed','human_verified','superseded'));
UPDATE memory_entries SET verification_status = CASE trust
    WHEN 'ai_unverified' THEN 'agent_generated' WHEN 'human' THEN 'human_reviewed' ELSE 'unverified' END;
ALTER TABLE memory_entries ADD COLUMN superseded_by INTEGER REFERENCES memory_entries(id);
ALTER TABLE memory_entries ADD COLUMN expires_at TEXT;
ALTER TABLE memory_entries ADD COLUMN review_after TEXT;
ALTER TABLE memory_entries ADD COLUMN related_tasks TEXT NOT NULL DEFAULT '[]';
ALTER TABLE memory_entries ADD COLUMN related_deliverables TEXT NOT NULL DEFAULT '[]';

CREATE TABLE memory_verification_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id INTEGER NOT NULL REFERENCES memory_entries(id),
    from_status TEXT,
    to_status TEXT NOT NULL,
    actor TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL
);
CREATE INDEX idx_memory_verif_entry ON memory_verification_events(entry_id, id);
CREATE TRIGGER memory_verif_no_update BEFORE UPDATE ON memory_verification_events
BEGIN SELECT RAISE(ABORT, 'verification history is append-only'); END;
CREATE TRIGGER memory_verif_no_delete BEFORE DELETE ON memory_verification_events
BEGIN SELECT RAISE(ABORT, 'verification history is append-only'); END;

CREATE TABLE memory_conflicts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    project_id INTEGER REFERENCES projects(id),
    agent_id TEXT REFERENCES agents(id),
    entry_a INTEGER NOT NULL REFERENCES memory_entries(id),
    entry_b INTEGER NOT NULL REFERENCES memory_entries(id),
    kind TEXT NOT NULL DEFAULT 'content_mismatch',
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','resolved','dismissed')),
    detected_at TEXT NOT NULL,
    resolved_by TEXT,
    resolution TEXT NOT NULL DEFAULT '',
    resolved_at TEXT,
    CHECK (entry_a < entry_b),
    UNIQUE (entry_a, entry_b)
);
CREATE INDEX idx_memory_conflicts_status ON memory_conflicts(status, project_id);

-- authoritative (human_verified) content cannot be rewritten in place; the sanctioned edit path first
-- downgrades the status in the same UPDATE, so only a raw rewrite of verified content is blocked
CREATE TRIGGER memory_verified_is_immutable BEFORE UPDATE OF title, content, key ON memory_entries
WHEN OLD.verification_status = 'human_verified' AND NEW.verification_status = 'human_verified'
BEGIN SELECT RAISE(ABORT, 'verified memory cannot be rewritten in place; supersede it or edit via the governed path'); END;
CREATE TRIGGER memory_superseded_is_final BEFORE UPDATE OF content, title, verification_status ON memory_entries
WHEN OLD.verification_status = 'superseded'
BEGIN SELECT RAISE(ABORT, 'superseded memory is final'); END;

-- full-text index (external content) kept in sync by triggers
CREATE VIRTUAL TABLE memory_fts USING fts5(title, content, key, tags, content='memory_entries', content_rowid='id');
INSERT INTO memory_fts(memory_fts) VALUES ('rebuild');
CREATE TRIGGER memory_fts_ai AFTER INSERT ON memory_entries BEGIN
    INSERT INTO memory_fts(rowid, title, content, key, tags) VALUES (new.id, new.title, new.content, new.key, new.tags);
END;
CREATE TRIGGER memory_fts_ad AFTER DELETE ON memory_entries BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, title, content, key, tags)
    VALUES ('delete', old.id, old.title, old.content, old.key, old.tags);
END;
CREATE TRIGGER memory_fts_au AFTER UPDATE OF title, content, key, tags ON memory_entries BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, title, content, key, tags)
    VALUES ('delete', old.id, old.title, old.content, old.key, old.tags);
    INSERT INTO memory_fts(rowid, title, content, key, tags) VALUES (new.id, new.title, new.content, new.key, new.tags);
END;
