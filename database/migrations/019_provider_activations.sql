-- WP7: per-project activation of an EXTERNAL AI provider (Anthropic, OpenAI). A row exists only after a verified owner consumed an
-- approved external_api_activation AND an approved external_data_transfer approval for this project. It bounds what may be sent:
-- a call budget (max_calls) and a lifetime (expires_at). Rows are append-only history: only the call counter and a one-time
-- revocation can change.
CREATE TABLE provider_activations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    provider TEXT NOT NULL,
    activated_by TEXT NOT NULL,
    activation_approval_id INTEGER NOT NULL REFERENCES approvals(id),
    transfer_approval_id INTEGER NOT NULL REFERENCES approvals(id),
    max_calls INTEGER NOT NULL CHECK (max_calls BETWEEN 1 AND 1000),
    calls_used INTEGER NOT NULL DEFAULT 0 CHECK (calls_used >= 0),
    activated_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    revoked_by TEXT,
    revoke_reason TEXT NOT NULL DEFAULT '',
    CHECK (calls_used <= max_calls)
);
CREATE INDEX idx_provider_activations_lookup ON provider_activations(project_id, provider);
CREATE TRIGGER provider_activations_no_delete BEFORE DELETE ON provider_activations
BEGIN SELECT RAISE(ABORT, 'provider activations are retained for the audit trail'); END;
CREATE TRIGGER provider_activations_immutable
BEFORE UPDATE OF project_id, provider, activated_by, activation_approval_id, transfer_approval_id, max_calls, activated_at, expires_at
ON provider_activations
BEGIN SELECT RAISE(ABORT, 'a provider activation can only be used or revoked'); END;
CREATE TRIGGER provider_activations_counter_only_grows BEFORE UPDATE OF calls_used ON provider_activations
WHEN NEW.calls_used < OLD.calls_used
BEGIN SELECT RAISE(ABORT, 'the call counter cannot go back'); END;
CREATE TRIGGER provider_activations_revoke_once BEFORE UPDATE ON provider_activations WHEN OLD.revoked_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'a revoked activation cannot change'); END;
