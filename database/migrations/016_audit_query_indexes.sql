-- Phase 9 (measured): audit queries sort by id DESC. The (column, at) indexes from 013 cannot serve that ordering, so SQLite built a
-- temporary B-tree over every matching row (45 ms for one actor on 26k rows). SQLite appends the rowid to every index entry, so a
-- single-column index returns rows already in id order and the LIMIT stops early.
DROP INDEX idx_audit_actor;
DROP INDEX idx_audit_action;
DROP INDEX idx_audit_result;
CREATE INDEX idx_audit_actor_id ON audit_log(actor);
CREATE INDEX idx_audit_action_id ON audit_log(action);
CREATE INDEX idx_audit_result_id ON audit_log(result);
CREATE INDEX idx_audit_project_id ON audit_log(project_id);
