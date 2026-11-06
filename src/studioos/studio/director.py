"""Studio Director service: turns an objective into a structured, reviewable execution plan and watches progress.

HONESTY: this is a deterministic, rule-based planner over the registered workflow definitions. It does not
use an AI model and does not understand objectives beyond keyword rules (documented in `RULES`). It never executes
work, never approves anything, and never bypasses governance: gated stages only produce PENDING approval requests
that a human must decide.
"""
from __future__ import annotations

import re
import sqlite3
from typing import Any, Optional

from pydantic import BaseModel, Field

from ..core.database import utcnow_iso
from ..core.exceptions import NotFoundError, PermissionDenied, StudioOSError, ValidationFailed
from ..core.identity import Permission
from ..core.models import AgentState, TaskStatus, VerificationStatus

# keyword -> (workflow id, weight). Highest total wins; ties and no match fall back to GAME_PRODUCTION.
RULES: list[tuple[str, str, int]] = [
    ("publish", "GAME_PRODUCTION", 3), ("release", "GAME_PRODUCTION", 3), ("launch", "GAME_PRODUCTION", 3),
    ("steam", "GAME_PRODUCTION", 2), ("qa", "GAME_PRODUCTION", 2), ("implement", "GAME_PRODUCTION", 2),
    ("production", "GAME_PRODUCTION", 1), ("ship", "GAME_PRODUCTION", 2),
    ("concept", "RPG_GAME_PRODUCTION", 3), ("planning", "RPG_GAME_PRODUCTION", 3), ("plan", "RPG_GAME_PRODUCTION", 2),
    ("design", "RPG_GAME_PRODUCTION", 2), ("rpg", "RPG_GAME_PRODUCTION", 2), ("quest", "RPG_GAME_PRODUCTION", 1),
    ("narrative", "RPG_GAME_PRODUCTION", 1), ("pitch", "RPG_GAME_PRODUCTION", 2),
    ("pipeline", "RPG_STUDIO_PIPELINE", 5), ("studio", "RPG_STUDIO_PIPELINE", 4), ("a-j", "RPG_STUDIO_PIPELINE", 4),
]
HOURS_PER_STAGE = 4        # placeholder per-stage effort used ONLY for rough sizing; not a prediction
DEFAULT_WORKFLOW = "GAME_PRODUCTION"


class PlannedTask(BaseModel):
    stage_id: str
    name: str
    agent_id: str
    agent_ready: bool
    depends_on: list[str] = Field(default_factory=list)       # effective prerequisites (skipped stages bridged)
    deliverables: list[str] = Field(default_factory=list)
    requires_approval: Optional[str] = None
    skipped: bool = False
    estimated_hours: float = 0.0


class ExecutionPlan(BaseModel):
    project_id: int
    objective: str
    workflow_id: str
    workflow_version: str
    chosen_because: list[str]
    parameters: dict[str, Any] = Field(default_factory=dict)
    tasks: list[PlannedTask]
    layers: list[list[str]]                                   # stages in dependency order; a layer's stages are independent
    blockers: list[str] = Field(default_factory=list)
    approvals_required: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    generated_at: str = Field(default_factory=utcnow_iso)
    planner: str = "rule-based (no AI model)"
    context_refs: list[str] = Field(default_factory=list)     # titles of reviewed/verified project memory retrieved
    estimated_hours: float = 0.0                              # HOURS_PER_STAGE x stages: rough sizing, not a forecast
    proposed_cost: Optional[float] = None                     # only when an `hourly_rate` parameter is supplied


class StudioDirectorService:
    def __init__(self, conn: sqlite3.Connection, tasks, workflows, workflow_registry, agents, approvals, identity,
                 budget=None, scheduler=None, audit=None):
        self.conn, self.tasks, self.workflows, self.wfr = conn, tasks, workflows, workflow_registry
        self.agents, self.approvals, self.identity = agents, approvals, identity
        self.budget, self.scheduler, self.audit = budget, scheduler, audit

    # --------------------------------------------------------------- planning
    def recommend_workflow(self, objective: str) -> tuple[str, list[str]]:
        words = set(re.findall(r"[a-z]+", objective.lower()))
        score: dict[str, int] = {}
        hits: dict[str, list[str]] = {}
        for kw, wf, weight in RULES:
            if any(w.startswith(kw) for w in words):
                score[wf] = score.get(wf, 0) + weight
                hits.setdefault(wf, []).append(kw)
        known = {w.id for w in self.wfr.list()}
        score = {k: v for k, v in score.items() if k in known}
        if not score:
            return DEFAULT_WORKFLOW, [f"no keyword matched; defaulting to the full pipeline {DEFAULT_WORKFLOW}"]
        best = max(sorted(score), key=lambda k: score[k])
        return best, [f"keywords {hits[best]} match {best} (score {score[best]})"]

    def plan_objective(self, project_id: int, objective: str, workflow_id: Optional[str] = None,
                       parameters: Optional[dict[str, Any]] = None, principal=None) -> ExecutionPlan:
        if getattr(self, "policy", None) is not None:       # None = anonymous: legacy open projects only
            self.policy.authorize("task.read", principal, project_id, resource="director.plan")
        project = self.tasks.get_project(project_id)
        if not objective or not objective.strip() or len(objective) > 2000:
            raise ValidationFailed("an objective of 1-2000 characters is required")
        if workflow_id:
            reasons = [f"workflow {workflow_id} chosen explicitly"]
        else:
            workflow_id, reasons = self.recommend_workflow(objective)
        wf = self.wfr.get(workflow_id)
        params = dict(parameters or {})
        included = {s.id for s in wf.stages if s.applies(params)}

        def eff(stage) -> list[str]:
            out: list[str] = []
            for d in stage.depends_on:
                out += [d] if d in included else eff(wf.stage(d))
            return list(dict.fromkeys(out))

        planned, blockers, approvals = [], [], []
        for s in wf.topological_stages():
            skipped = s.id not in included
            ready = False
            try:
                ready = self.agents.get_record(s.agent).lifecycle_state == AgentState.READY
            except NotFoundError:
                pass
            if not skipped and not ready:
                blockers.append(f"stage '{s.id}': agent '{s.agent}' is not ready")
            if not skipped and s.approval_category:
                approvals.append(f"stage '{s.id}' needs an approved {s.approval_category.value}")
            planned.append(PlannedTask(stage_id=s.id, name=s.name, agent_id=s.agent, agent_ready=ready,
                                       depends_on=[] if skipped else eff(s), deliverables=s.deliverables,
                                       requires_approval=s.approval_category.value if s.approval_category else None,
                                       skipped=skipped, estimated_hours=0.0 if skipped else float(HOURS_PER_STAGE)))
        live = [t for t in planned if not t.skipped]
        layers, done = [], set()
        while len(done) < len(live):
            layer = [t.stage_id for t in live if t.stage_id not in done and set(t.depends_on) <= done]
            if not layer:
                raise ValidationFailed("workflow has a dependency cycle")
            layers.append(layer)
            done.update(layer)
        recs: list[str] = []
        if self.budget is not None and self.budget.summary(project_id).approved is None:
            recs.append("No approved budget: planned costs cannot be committed until a human approves one.")
        if project.status != "active":
            blockers.append(f"project is {project.status}")
        if approvals:
            recs.append("Run prepare_approval_requests() after instantiating so humans can decide gated stages early.")
        skipped_names = [t.stage_id for t in planned if t.skipped]
        if skipped_names:
            recs.append(f"Stages skipped by parameters: {skipped_names}.")
        hours = float(HOURS_PER_STAGE * len(live))
        rate = params.get("hourly_rate")
        cost = round(hours * float(rate), 2) if isinstance(rate, (int, float)) and rate >= 0 else None
        if cost is not None:
            recs.append(f"Proposed cost {cost} is a rough proposal (placeholder hours); it is not committed until a "
                        "human approves a budget.")
        recs.append("Start in planning_only mode; switch to manual_execution only when you intend work to begin.")
        return ExecutionPlan(project_id=project_id, objective=objective.strip(), workflow_id=wf.id,
                             workflow_version=wf.version, chosen_because=reasons, parameters=params, tasks=planned,
                             layers=layers, blockers=blockers, approvals_required=approvals, recommendations=recs,
                             context_refs=self.project_context(project_id), estimated_hours=hours, proposed_cost=cost)

    def project_context(self, project_id: int, limit: int = 10) -> list[str]:
        """Titles of the human-reviewed/verified memory of THIS project (never another project's)."""
        mem = getattr(self, "memory", None)
        if mem is None:
            return []
        try:
            entries = mem.retrieve(project_id=project_id, include_studio=False,
                                   min_verification=VerificationStatus.HUMAN_REVIEWED)
        except StudioOSError:        # context is advisory; a refused lookup must not stop planning
            return []
        return [e.title for e in entries[:limit]]

    def collaboration_map(self, plan: "ExecutionPlan") -> dict[str, dict]:
        """Who hands what to whom: for each planned stage, the specialist, who it receives work from and which
        deliverables are handed over. Hand-offs are task dependencies, not free-form agent instructions."""
        by_stage = {t.stage_id: t for t in plan.tasks}
        out: dict[str, dict] = {}
        for t in plan.tasks:
            if t.skipped:
                continue
            ups = [by_stage[d] for d in t.depends_on if d in by_stage]
            out[t.stage_id] = {"agent": t.agent_id,
                               "receives_from": sorted({u.agent_id for u in ups}),
                               "handoff_deliverables": [d for u in ups for d in u.deliverables]}
        return out

    def instantiate(self, plan: ExecutionPlan, principal, mode: str = "planning_only", start: bool = True):
        """Create the workflow run (and its tasks) for a plan. Needs a verified human operator."""
        who = self.identity.require_human(principal, Permission.OPERATE)
        if getattr(self, "policy", None) is None:
            raise PermissionDenied("policy engine is not configured: refusing the action")
        self.policy.enforce("production", "operate", principal=who, project_id=plan.project_id)
        run = self.workflows.initialize(plan.workflow_id, plan.project_id, who, mode, plan.parameters)
        if start:
            run = self.workflows.start(run.id, who)
        if self.audit:
            self.audit.log(who, "director.plan_instantiated", "workflow_run", str(run.id), category="workflow",
                           details={"objective": plan.objective[:200], "workflow": plan.workflow_id},
                           project_id=plan.project_id)
        return run

    def prepare_approval_requests(self, run_id: int) -> list[int]:
        """File PENDING approval requests for the gated stages of a run. A human must decide them."""
        run = self.workflows.get_run(run_id)
        system = self.identity.issue_system("studio_director")
        ids: list[int] = []
        for st in self.workflows._stages(run_id):
            task = self.tasks.get_task(st["task_id"])
            if not task.approval_category or task.status in (TaskStatus.COMPLETED, TaskStatus.CANCELLED):
                continue
            if self.conn.execute("SELECT 1 FROM approvals WHERE task_id=? AND category=? AND status='pending'",
                                 (task.id, task.approval_category.value)).fetchone():
                continue
            ap = self.approvals.request(task.approval_category, f"Stage '{st['stage_id']}' of run {run_id}: {task.title}",
                                        system, task_id=task.id,
                                        details=f"Requested by the Studio Director plan for project {run.project_id}. "
                                                "Nothing proceeds until a human decides.")
            ids.append(ap.id)
        return ids

    # -------------------------------------------------------------- monitoring
    def monitor(self, project_id: int) -> dict[str, Any]:
        """Progress, blockers, recommendations and the decisions that need a human - from recorded facts only."""
        self.tasks.get_project(project_id)
        tasks = self.tasks.list_tasks(project_id=project_id)
        counts: dict[str, int] = {}
        for t in tasks:
            counts[t.status.value] = counts.get(t.status.value, 0) + 1
        blockers = []
        for t in tasks:
            if t.status == TaskStatus.BLOCKED:
                blockers.append({"task_id": t.id, "title": t.title, "why": self.tasks.readiness(t.id)["reasons"] or ["blocked"]})
            elif t.status == TaskStatus.FAILED:
                blockers.append({"task_id": t.id, "title": t.title, "why": ["failed"]})
        for rec in self.agents.list_records():
            if rec.lifecycle_state in (AgentState.ERROR, AgentState.PAUSED) and any(
                    t.assignee_agent_id == rec.id and t.status not in (TaskStatus.COMPLETED, TaskStatus.CANCELLED) for t in tasks):
                blockers.append({"agent_id": rec.id, "why": [f"agent is {rec.lifecycle_state.value}: {rec.last_error or 'paused'}"]})
        escalations = []
        for ap in self.approvals.pending():
            if ap.project_id in (None, project_id) and (ap.project_id == project_id or (ap.task_id and
                                                         self.tasks.get_task(ap.task_id).project_id == project_id)):
                escalations.append({"type": "approval", "id": ap.id, "category": ap.category.value, "risk": ap.risk.value,
                                    "subject": ap.subject})
        for t in tasks:
            if t.status == TaskStatus.REVIEW:
                escalations.append({"type": "review", "task_id": t.id, "title": t.title})
        for w in self.tasks.waiting_approval(project_id):
            escalations.append({"type": "waiting_approval", **w})
        overdue = [t.id for t in self.scheduler.overdue(project_id=project_id)] if self.scheduler else []
        recs = []
        if escalations:
            recs.append(f"{len(escalations)} decision(s) are waiting for a human.")
        if blockers:
            recs.append("Resolve blockers before scheduling more work.")
        if overdue:
            recs.append(f"{len(overdue)} task(s) are overdue.")
        runs = [self.workflows.progress(r.id) for r in self.workflows.list_runs(project_id)]
        if not runs:
            recs.append("No workflow run exists for this project; create a plan with plan_objective().")
        extra: dict[str, Any] = {}
        deliv = getattr(self, "deliverables", None)
        if deliv is not None:
            waiting = deliv.list(project_id, status="in_review")
            for d in waiting:
                escalations.append({"type": "deliverable_review", "deliverable_id": d.id, "title": d.title})
            extra["unaccepted_completed_tasks"] = deliv.unaccepted_completed_tasks(project_id)
            if extra["unaccepted_completed_tasks"]:
                recs.append("Some completed tasks have deliverables that are not approved: completion is not acceptance.")
        rec_svc = getattr(self, "recovery", None)
        if rec_svc is not None:
            extra["stalled"] = rec_svc.stalled_tasks(project_id)
            if extra["stalled"]:
                recs.append(f"{len(extra['stalled'])} task(s) look stalled.")
        return {"project_id": project_id, "generated_at": utcnow_iso(), "tasks_by_status": counts, "runs": runs,
                "blockers": blockers, "escalations": escalations, "overdue": overdue, "recommendations": recs, **extra}

    def studio_report(self, project_id: int) -> dict[str, Any]:
        """Coordinator report composed only from persisted facts (monitor + gates + releases + failures)."""
        rep = self.monitor(project_id)
        q, rel = getattr(self, "quality", None), getattr(self, "releases", None)
        rep["quality_gates"] = {g.gate_type: g.status for g in q.status(project_id)} if q else {}
        rep["releases"] = [{"version": r.version, "status": r.status} for r in rel.list(project_id)] if rel else []
        rep["failures"] = self.recovery.failure_report(project_id) if getattr(self, "recovery", None) else {}
        return rep
