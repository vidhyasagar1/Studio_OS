-- WP9: persisted Studio Director plans (rule-based or AI-assisted proposals that a human must approve before anything is created)
-- and recorded stage outcomes for outcome-based branching inside a workflow run.

ALTER TABLE workflow_run_stages ADD COLUMN loop_no INTEGER NOT NULL DEFAULT 0;   -- 0 = original stage, n = n-th rework copy

CREATE TABLE workflow_stage_outcomes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES workflow_runs(id),
    stage_id TEXT NOT NULL,                                -- the stage INSTANCE ("quality_assurance" or "quality_assurance#1")
    outcome TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('continue', 'skip', 'rework')),
    loop_no INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT '{}',
    recorded_by TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    UNIQUE (run_id, stage_id)                              -- one outcome per stage instance: recording twice is refused
);
CREATE TRIGGER workflow_stage_outcomes_no_update BEFORE UPDATE ON workflow_stage_outcomes
BEGIN SELECT RAISE(ABORT, 'stage outcomes are append-only'); END;
CREATE TRIGGER workflow_stage_outcomes_no_delete BEFORE DELETE ON workflow_stage_outcomes
BEGIN SELECT RAISE(ABORT, 'stage outcomes are append-only'); END;

CREATE TABLE director_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    objective_json TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    planner TEXT NOT NULL,
    planning_mode TEXT NOT NULL CHECK (planning_mode IN ('rule_based', 'ai_assisted')),
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'rejected', 'instantiated')),
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    decision_note TEXT NOT NULL DEFAULT '',
    run_id INTEGER REFERENCES workflow_runs(id),
    instantiated_by TEXT,
    instantiated_at TEXT
);
CREATE INDEX idx_director_plans_project ON director_plans(project_id, id);
CREATE TRIGGER director_plans_insert_is_draft BEFORE INSERT ON director_plans WHEN NEW.status <> 'draft'
BEGIN SELECT RAISE(ABORT, 'a plan is created as a draft'); END;
CREATE TRIGGER director_plans_no_delete BEFORE DELETE ON director_plans
BEGIN SELECT RAISE(ABORT, 'plans are retained for the audit trail'); END;
CREATE TRIGGER director_plans_core_immutable
BEFORE UPDATE OF project_id, objective_json, plan_json, planner, planning_mode, created_by, created_at ON director_plans
BEGIN SELECT RAISE(ABORT, 'a plan is immutable once created'); END;
CREATE TRIGGER director_plans_status_flow BEFORE UPDATE OF status ON director_plans
WHEN NOT ((OLD.status = 'draft' AND NEW.status IN ('approved', 'rejected')) OR (OLD.status = 'approved' AND NEW.status = 'instantiated'))
BEGIN SELECT RAISE(ABORT, 'invalid plan status change'); END;
CREATE TRIGGER director_plans_decision_needs_decider BEFORE UPDATE OF status ON director_plans
WHEN NEW.status IN ('approved', 'rejected') AND (NEW.decided_by IS NULL OR NEW.decided_by = '' OR NEW.decided_at IS NULL)
BEGIN SELECT RAISE(ABORT, 'a plan decision records who decided and when'); END;
CREATE TRIGGER director_plans_instantiation_needs_run BEFORE UPDATE OF status ON director_plans
WHEN NEW.status = 'instantiated' AND (NEW.run_id IS NULL OR NEW.instantiated_by IS NULL)
BEGIN SELECT RAISE(ABORT, 'an instantiated plan records its run and who did it'); END;
CREATE TRIGGER director_plans_decision_is_final BEFORE UPDATE OF decided_by, decided_at, decision_note ON director_plans
WHEN OLD.decided_by IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'a plan decision is final'); END;
