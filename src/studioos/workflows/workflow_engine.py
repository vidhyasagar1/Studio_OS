"""Workflow engine: turns a workflow definition into tasks for a project and manages the run.

It plans and tracks. It never executes agent work, and never triggers paid or external actions.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Optional

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import NotFoundError, ValidationFailed, WorkflowError
from ..core.identity import Permission, actor_name
from ..core.models import (RunStatus, TaskStatus, TERMINAL_STATUSES, WorkflowEvent, WorkflowRun)
from ..tasks.task_manager import TaskManager
from .workflow_registry import WorkflowRegistry

MODES = ("planning_only", "manual_execution")


class WorkflowEngine:
    def __init__(self, conn: sqlite3.Connection, tasks: TaskManager, registry: WorkflowRegistry,
                 audit=None, events=None):
        self.conn, self.tasks, self.registry = conn, tasks, registry
        self.audit, self.events = audit, events
        self._syncing = False

    policy = None            # PolicyManager, injected by the orchestrator
    identity = None          # IdentityService, injected by the orchestrator (outcomes need a verified human)

    def _authorize(self, project_id: int, actor, key: str) -> None:
        """Central project authorization for run controls (`workflow.create|execute|mode`). Without a policy engine (bare
        unit-test construction) nothing is enforced; the orchestrator always injects one."""
        if self.policy is not None:
            self.policy.authorize(key, actor, project_id, resource="workflow")

    # ------------------------------------------------------------ bookkeeping
    def _event(self, run_id: int, event: str, actor: str, stage_id: Optional[str] = None, **details: Any):
        self.conn.execute(
            "INSERT INTO workflow_events (run_id,at,event,stage_id,actor,details) VALUES (?,?,?,?,?,?)",
            (run_id, utcnow_iso(), event, stage_id, actor_name(actor), json.dumps(details)))
        if self.audit:
            self.audit.log(actor, f"workflow.{event}", "workflow_run", str(run_id), category="workflow",
                           details={"stage": stage_id, **details})
        if self.events:
            self.events.publish(f"workflow.{event}", {"run_id": run_id, "stage": stage_id, **details})

    def _set_run_status(self, run_id: int, status: RunStatus, expected: Optional[RunStatus] = None) -> None:
        """With `expected`, a compare-and-set: the move applies only if the run is still in the status the caller validated against,
        so concurrent callers cannot all apply the same lifecycle move (duplicate events, tasks cancelled twice)."""
        if expected is None:
            self.conn.execute("UPDATE workflow_runs SET status=?, updated_at=? WHERE id=?",
                              (status.value, utcnow_iso(), run_id))
            return
        res = self.conn.execute("UPDATE workflow_runs SET status=?, updated_at=? WHERE id=? AND status=?",
                                (status.value, utcnow_iso(), run_id, expected.value))
        if res.rowcount != 1:
            raise WorkflowError(f"run {run_id} changed while it was being {status.value}; reload and retry")

    def get_run(self, run_id: int) -> WorkflowRun:
        r = self.conn.execute("SELECT * FROM workflow_runs WHERE id=?", (run_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"workflow run {run_id} not found")
        d = dict(r)
        d["parameters"] = json.loads(d.get("parameters") or "{}")
        return WorkflowRun(**d)

    def list_runs(self, project_id: Optional[int] = None) -> list[WorkflowRun]:
        q, args = "SELECT id FROM workflow_runs", ()
        if project_id is not None:
            q, args = q + " WHERE project_id=?", (project_id,)
        return [self.get_run(r[0]) for r in self.conn.execute(q + " ORDER BY id", args)]

    def events_for(self, run_id: int) -> list[WorkflowEvent]:
        self.get_run(run_id)
        out = []
        for r in self.conn.execute("SELECT * FROM workflow_events WHERE run_id=? ORDER BY id", (run_id,)):
            d = dict(r)
            d["details"] = json.loads(d["details"])
            out.append(WorkflowEvent(**d))
        return out

    def _stages(self, run_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM workflow_run_stages WHERE run_id=? ORDER BY task_id", (run_id,)).fetchall()

    def _stage_row(self, run_id: int, stage_id: str) -> sqlite3.Row:
        r = self.conn.execute("SELECT * FROM workflow_run_stages WHERE run_id=? AND stage_id=?",
                              (run_id, stage_id)).fetchone()
        if r is None:
            raise NotFoundError(f"stage '{stage_id}' not found in run {run_id}")
        return r

    def run_for_task(self, task_id: int) -> Optional[WorkflowRun]:
        r = self.conn.execute("SELECT run_id FROM workflow_run_stages WHERE task_id=?", (task_id,)).fetchone()
        return self.get_run(r[0]) if r else None

    def mode_for_task(self, task_id: int) -> Optional[str]:
        run = self.run_for_task(task_id)
        return run.mode if run else None

    # -------------------------------------------------------------- lifecycle
    def register_definitions(self, actor) -> list[dict]:
        """Persist every registered definition as an immutable (workflow, version, hash) row. Central studio action
        `workflow.register_definitions`: a verified human with change_governance or the `system:workflow` component. The actor is
        explicit: a missing principal never defaults to system authority."""
        if self.policy is not None:
            self.policy.authorize_studio("workflow.register_definitions", actor)
        out = []
        for wf in self.registry.list():
            with transaction(self.conn):
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO workflow_definitions (workflow_id,version,content_hash,definition,registered_at) "
                    "VALUES (?,?,?,?,?)", (wf.id, wf.version, wf.content_hash, wf.model_dump_json(), utcnow_iso()))
                if cur.rowcount and self.audit:
                    self.audit.log(actor, "workflow.definition_registered", "workflow", wf.id, category="workflow",
                                   details={"version": wf.version, "hash": wf.content_hash})
            out.append({"workflow_id": wf.id, "version": wf.version, "hash": wf.content_hash, "new": bool(cur.rowcount)})
        return out

    def definition_versions(self, workflow_id: str) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT workflow_id, version, content_hash, registered_at FROM workflow_definitions "
            "WHERE workflow_id=? ORDER BY id", (workflow_id,))]

    def initialize(self, workflow_id: str, project_id: int, actor, mode: str = "planning_only",
                   parameters: Optional[dict[str, Any]] = None) -> WorkflowRun:
        self._authorize(project_id, actor, "workflow.create")
        if mode not in MODES:
            raise ValidationFailed(f"mode must be one of {MODES}")
        parameters = dict(parameters or {})
        for k, v in parameters.items():
            if not isinstance(k, str) or not isinstance(v, (str, int, float, bool, type(None))) or len(str(v)) > 200:
                raise ValidationFailed("workflow parameters must be short scalar values")
        wf = self.registry.get(workflow_id)
        project = self.tasks.get_project(project_id)
        if project.status != "active":
            raise WorkflowError(f"project {project_id} is {project.status}; workflows can only start on active projects")
        included = {s.id for s in wf.stages if s.applies(parameters)}
        skipped = [s.id for s in wf.stages if s.id not in included]
        if not included:
            raise WorkflowError("the given parameters exclude every stage of this workflow")

        def effective_deps(stage) -> list[str]:          # skipped prerequisites are bridged to THEIR prerequisites
            out: list[str] = []
            for d in stage.depends_on:
                if d in included:
                    out.append(d)
                else:
                    out += effective_deps(wf.stage(d))
            return list(dict.fromkeys(out))

        for s in wf.stages:                               # fail early, before creating anything
            if s.id in included:
                self.tasks._require_active_agent(s.agent)
        now = utcnow_iso()
        with transaction(self.conn):
            cur = self.conn.execute(
                "INSERT INTO workflow_runs (workflow_id,project_id,mode,created_by,created_at,updated_at,parameters,"
                "workflow_version) VALUES (?,?,?,?,?,?,?,?)",
                (wf.id, project_id, mode, actor_name(actor), now, now, json.dumps(parameters), wf.version))
            run_id = cur.lastrowid
            task_ids: dict[str, int] = {}
            for s in wf.topological_stages():
                if s.id not in included:
                    continue
                t = self.tasks.create_task(
                    project_id, s.name,
                    description=f"{s.description}\n\n(workflow {wf.id} v{wf.version}, stage '{s.id}')",
                    priority=s.priority, acceptance_criteria=s.acceptance_criteria,
                    deliverables=s.deliverables, approval_category=s.approval_category,
                    assignee_agent_id=s.agent, actor=actor)
                task_ids[s.id] = t.id
                self.conn.execute(
                    "INSERT INTO workflow_run_stages (run_id,stage_id,task_id,max_retries) VALUES (?,?,?,?)",
                    (run_id, s.id, t.id, s.max_retries if s.max_retries is not None else wf.max_retries))
            for s in wf.stages:
                if s.id in included:
                    for dep in effective_deps(s):
                        self.tasks.add_dependency(task_ids[s.id], task_ids[dep], actor)
            for tid in task_ids.values():
                self.tasks.submit(tid, actor)
            self._event(run_id, "initialized", actor, workflow=wf.id, version=wf.version, mode=mode,
                        tasks=len(task_ids), skipped_stages=skipped, parameters=parameters)
        return self.get_run(run_id)

    def recover_after_restart(self, actor: str = "system:workflow") -> dict[str, Any]:
        """Re-synchronise persisted runs after a restart. Idempotent. Nothing is re-executed automatically:
        runs resume from their stored state, and anything that was mid-flight is surfaced for a human."""
        resynced, stuck = [], []
        for run in self.list_runs():
            if run.status in (RunStatus.RUNNING, RunStatus.PAUSED):
                if run.status == RunStatus.RUNNING:
                    self._refresh(run.id)
                resynced.append(run.id)
                for st in self._stages(run.id):
                    task = self.tasks.get_task(st["task_id"])
                    if task.status == TaskStatus.IN_PROGRESS:
                        stuck.append({"run_id": run.id, "stage": st["stage_id"], "task_id": task.id})
        if resynced:
            for rid in resynced:
                with transaction(self.conn):
                    self._event(rid, "recovered_after_restart", actor, in_progress_tasks=len(stuck))
        return {"runs_resynced": resynced, "in_progress_needing_attention": stuck}

    def start(self, run_id: int, actor: str) -> WorkflowRun:
        run = self.get_run(run_id)
        self._authorize(run.project_id, actor, "workflow.execute")
        if run.status != RunStatus.INITIALIZED:
            raise WorkflowError(f"run {run_id} is {run.status.value}; only initialized runs can start")
        with transaction(self.conn):
            self._set_run_status(run_id, RunStatus.RUNNING, expected=run.status)
            self._event(run_id, "started", actor)
        self._refresh(run_id)
        return self.get_run(run_id)

    def pause(self, run_id: int, actor: str) -> WorkflowRun:
        run = self.get_run(run_id)
        self._authorize(run.project_id, actor, "workflow.execute")
        if run.status != RunStatus.RUNNING:
            raise WorkflowError(f"only a running run can be paused (is {run.status.value})")
        with transaction(self.conn):
            self._set_run_status(run_id, RunStatus.PAUSED, expected=run.status)
            self._event(run_id, "paused", actor)
        return self.get_run(run_id)

    def resume(self, run_id: int, actor: str) -> WorkflowRun:
        run = self.get_run(run_id)
        self._authorize(run.project_id, actor, "workflow.execute")
        if run.status != RunStatus.PAUSED:
            raise WorkflowError(f"only a paused run can be resumed (is {run.status.value})")
        with transaction(self.conn):
            self._set_run_status(run_id, RunStatus.RUNNING, expected=run.status)
            self._event(run_id, "resumed", actor)
        self._refresh(run_id)
        return self.get_run(run_id)

    def cancel(self, run_id: int, actor: str, reason: str = "") -> WorkflowRun:
        run = self.get_run(run_id)
        self._authorize(run.project_id, actor, "workflow.execute")
        if run.status in (RunStatus.COMPLETED, RunStatus.CANCELLED):
            raise WorkflowError(f"run {run_id} is already {run.status.value}")
        with transaction(self.conn):
            # Verify under the write lock BEFORE the side effects: cancelling the tasks below triggers an automatic run-status
            # sync, so a compare-and-set on the final write would see that sync's change instead of a concurrent caller's.
            if self.get_run(run_id).status != run.status:
                raise WorkflowError(f"run {run_id} changed while it was being cancelled; reload and retry")
            cancelled = 0
            for st in self._stages(run_id):
                t = self.tasks.get_task(st["task_id"])
                if t.status not in TERMINAL_STATUSES:
                    self.tasks.transition(t.id, TaskStatus.CANCELLED, actor, f"run cancelled: {reason}")
                    cancelled += 1
            self._set_run_status(run_id, RunStatus.CANCELLED)
            self._event(run_id, "cancelled", actor, reason=reason, tasks_cancelled=cancelled)
        return self.get_run(run_id)

    def switch_mode(self, run_id: int, mode: str, actor: str) -> WorkflowRun:
        """Deliberate, audited change (e.g. planning_only -> manual_execution)."""
        if mode not in MODES:
            raise ValidationFailed(f"mode must be one of {MODES}")
        run = self.get_run(run_id)
        self._authorize(run.project_id, actor, "workflow.mode")
        if run.status in (RunStatus.COMPLETED, RunStatus.CANCELLED):
            raise WorkflowError("cannot change mode of a finished run")
        with transaction(self.conn):
            self.conn.execute("UPDATE workflow_runs SET mode=?, updated_at=? WHERE id=?",
                              (mode, utcnow_iso(), run_id))
            self._event(run_id, "mode_changed", actor, from_mode=run.mode, to_mode=mode)
        return self.get_run(run_id)

    # ---------------------------------------------------------------- stages
    def task_for_stage(self, run_id: int, stage_id: str) -> int:
        return self._stage_row(run_id, stage_id)["task_id"]

    def begin_stage(self, run_id: int, stage_id: str, actor: str, approval_id: Optional[int] = None):
        run = self.get_run(run_id)
        self._authorize(run.project_id, actor, "workflow.execute")
        if run.mode == "planning_only":
            raise WorkflowError("run is planning-only: stages cannot be started. "
                                "Switch mode deliberately with switch_mode().")
        if run.status != RunStatus.RUNNING:
            raise WorkflowError(f"run {run_id} is {run.status.value}, not running")
        task_id = self.task_for_stage(run_id, stage_id)
        t = self.tasks.transition(task_id, TaskStatus.IN_PROGRESS, actor, "stage started", approval_id)
        with transaction(self.conn):
            self._event(run_id, "stage_started", actor, stage_id)
        return t

    def fail_stage(self, run_id: int, stage_id: str, actor: str, reason: str = ""):
        self._authorize(self.get_run(run_id).project_id, actor, "workflow.execute")
        task_id = self.task_for_stage(run_id, stage_id)
        t = self.tasks.transition(task_id, TaskStatus.FAILED, actor, reason or "stage failed")
        with transaction(self.conn):
            self._event(run_id, "stage_failed", actor, stage_id, reason=reason)
        self._refresh(run_id)
        return t

    def retry_stage(self, run_id: int, stage_id: str, actor: str):
        self._authorize(self.get_run(run_id).project_id, actor, "workflow.execute")
        st = self._stage_row(run_id, stage_id)
        if self.get_run(run_id).status in (RunStatus.CANCELLED, RunStatus.COMPLETED):
            raise WorkflowError("run is finished")
        if st["attempts"] >= st["max_retries"]:
            raise WorkflowError(f"stage '{stage_id}' exhausted its {st['max_retries']} retries")
        with transaction(self.conn):
            self.conn.execute("UPDATE workflow_run_stages SET attempts=attempts+1 WHERE run_id=? AND stage_id=?",
                              (run_id, stage_id))
            self.tasks.transition(st["task_id"], TaskStatus.PENDING, actor,
                                  f"retry {st['attempts'] + 1}/{st['max_retries']}")
            self._event(run_id, "stage_retried", actor, stage_id, attempt=st["attempts"] + 1)
        self._refresh(run_id)
        return self.tasks.get_task(st["task_id"])

    def recover(self, run_id: int, actor: str) -> dict[str, list[str]]:
        """Retry every failed stage that has retries left; report the exhausted ones."""
        self._authorize(self.get_run(run_id).project_id, actor, "workflow.execute")
        retried, exhausted = [], []
        for st in self._stages(run_id):
            if self.tasks.get_task(st["task_id"]).status == TaskStatus.FAILED:
                if st["attempts"] < st["max_retries"]:
                    self.retry_stage(run_id, st["stage_id"], actor)
                    retried.append(st["stage_id"])
                else:
                    exhausted.append(st["stage_id"])
        with transaction(self.conn):
            self._event(run_id, "recovery", actor, retried=retried, exhausted=exhausted)
        self.sync_status(run_id)
        return {"retried": retried, "exhausted": exhausted}

    # ------------------------------------------------- outcomes (branching) and checkpoints
    _NOT_STARTED = {TaskStatus.DRAFT, TaskStatus.PENDING, TaskStatus.BLOCKED, TaskStatus.READY, TaskStatus.ASSIGNED}

    def _graph(self, run: WorkflowRun) -> tuple[Any, dict[str, list[str]], set[str]]:
        """(definition, effective prerequisites per included stage, included stage ids) for a run. Outcomes need the SAME definition
        version the run was created from."""
        wf = self.registry.get(run.workflow_id)
        if wf.version != run.workflow_version:
            raise WorkflowError(f"run {run.id} was created from {wf.id} v{run.workflow_version}; outcome branching needs that "
                                f"definition (the registry has v{wf.version})")
        included = {s.stage_id.split("#")[0] for s in self._stage_objs(run.id) if "#" not in s.stage_id}
        inc = {sid for sid in included}

        def eff(stage_id: str) -> list[str]:
            out: list[str] = []
            for d in wf.stage(stage_id).depends_on:
                out += [d] if d in inc else eff(d)
            return list(dict.fromkeys(out))
        return wf, {sid: eff(sid) for sid in inc}, inc

    class _S:
        __slots__ = ("stage_id", "task_id", "loop_no", "attempts", "max_retries")

        def __init__(self, r):
            self.stage_id, self.task_id, self.loop_no = r["stage_id"], r["task_id"], r["loop_no"]
            self.attempts, self.max_retries = r["attempts"], r["max_retries"]

    def _stage_objs(self, run_id: int) -> list["_S"]:
        return [self._S(r) for r in self._stages(run_id)]

    def _instances(self, run_id: int, base: str) -> list["_S"]:
        return [s for s in self._stage_objs(run_id) if s.stage_id.split("#")[0] == base]

    @staticmethod
    def _closure(graph: dict[str, list[str]], start: set[str]) -> set[str]:
        """`start` plus every stage that (transitively) depends on one of them."""
        out, changed = set(start), True
        while changed:
            changed = False
            for sid, deps in graph.items():
                if sid not in out and out & set(deps):
                    out.add(sid)
                    changed = True
        return out

    def outcomes(self, run_id: int) -> list[dict]:
        return [dict(r) | {"details": json.loads(r["details"] or "{}")} for r in self.conn.execute(
            "SELECT * FROM workflow_stage_outcomes WHERE run_id=? ORDER BY id", (run_id,))]

    def record_outcome(self, run_id: int, stage_id: str, outcome: str, actor, note: str = "") -> dict[str, Any]:
        """A verified HUMAN with review rights records the outcome of a COMPLETED stage instance; the stage definition's rule for that
        outcome then decides what happens next (continue / skip later stages / bounded rework). Recording is permanent and a stage
        instance can have only one outcome. Nothing is executed: rework only creates new pending tasks."""
        run = self.get_run(run_id)
        if getattr(self, "identity", None) is not None:      # outcomes steer the work: only a verified human with review rights
            self.identity.require_human(actor, Permission.REVIEW_TASKS)
        self._authorize(run.project_id, actor, "workflow.outcome")
        if run.status != RunStatus.RUNNING:
            raise WorkflowError(f"run {run_id} is {run.status.value}; outcomes can only be recorded on a running run")
        if not isinstance(note, str) or len(note) > 1000:
            raise ValidationFailed("the note must be text of at most 1000 characters")
        st = self._stage_row(run_id, stage_id)
        wf, graph, included = self._graph(run)
        base = stage_id.split("#")[0]
        rule = wf.stage(base).outcomes.get(outcome)
        if rule is None:
            raise ValidationFailed(f"stage '{base}' has no outcome '{outcome}' (declared: {sorted(wf.stage(base).outcomes) or 'none'})")
        if self.tasks.get_task(st["task_id"]).status != TaskStatus.COMPLETED:
            raise WorkflowError(f"stage instance '{stage_id}' is not completed yet: an outcome describes finished work")
        if self.conn.execute("SELECT 1 FROM workflow_stage_outcomes WHERE run_id=? AND stage_id=?", (run_id, stage_id)).fetchone():
            raise WorkflowError(f"an outcome was already recorded for '{stage_id}'")
        details: dict[str, Any] = {}
        with transaction(self.conn):
            if self.conn.execute("SELECT 1 FROM workflow_stage_outcomes WHERE run_id=? AND stage_id=?",
                                 (run_id, stage_id)).fetchone():                  # re-check under the write lock (concurrent callers)
                raise WorkflowError(f"an outcome was already recorded for '{stage_id}'")
            if rule.action == "skip":
                details = self._apply_skip(run_id, graph, included, base, rule.targets, actor)
            elif rule.action == "rework":
                details = self._apply_rework(run, wf, graph, included, base, stage_id, rule, note, actor)
            self.conn.execute(
                "INSERT INTO workflow_stage_outcomes (run_id,stage_id,outcome,action,loop_no,note,details,recorded_by,recorded_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)", (run_id, stage_id, outcome, rule.action, st["loop_no"], note.strip(),
                                                json.dumps(details), actor_name(actor), utcnow_iso()))
            self._event(run_id, "outcome_recorded", actor, stage_id, outcome=outcome, action=rule.action, **details)
            self._checkpoint(run_id, actor, f"after outcome '{outcome}' of {stage_id}")
        self._refresh(run_id)
        return {"run_id": run_id, "stage": stage_id, "outcome": outcome, "action": rule.action, **details}

    def _apply_skip(self, run_id: int, graph, included, base: str, targets: list[str], actor) -> dict[str, Any]:
        victims = self._closure(graph, {t for t in targets if t in included})
        started = []
        to_cancel = []
        for sid in sorted(victims):
            for inst in self._instances(run_id, sid):
                t = self.tasks.get_task(inst.task_id)
                if t.status in self._NOT_STARTED:
                    to_cancel.append((inst, t))
                elif t.status not in (TaskStatus.CANCELLED,):
                    started.append(inst.stage_id)
        if started:
            raise WorkflowError(f"cannot skip: these stages have already started or finished: {sorted(started)}")
        for inst, t in to_cancel:
            self.tasks.transition(t.id, TaskStatus.CANCELLED, actor, f"descoped by the outcome of '{base}'")
        return {"cancelled_stages": [i.stage_id for i, _ in to_cancel]}

    def _apply_rework(self, run, wf, graph, included, base: str, instance: str, rule, note: str, actor) -> dict[str, Any]:
        run_id, target = run.id, rule.target
        used = self.conn.execute("SELECT COUNT(*) FROM workflow_stage_outcomes WHERE run_id=? AND action='rework' "
                                 "AND (stage_id=? OR stage_id LIKE ?)", (run_id, base, base + "#%")).fetchone()[0]
        if used >= rule.max_loops:
            raise WorkflowError(f"rework limit reached for '{base}' ({rule.max_loops} loop(s) already used): a human must decide "
                                "how to proceed (change the plan or cancel the run)")
        if target not in included:
            raise WorkflowError(f"rework target '{target}' is not part of this run")
        n = used + 1
        redo = {s for s in included if s in (self._closure(graph, {target}) & ({base} | self._ancestors_in(graph, base)))}
        redo |= {target, base}
        # downstream stages must not have started: they would have consumed the work being redone
        downstream = {sid for sid, deps in graph.items() if base in deps}
        for sid in downstream:
            for inst in self._instances(run_id, sid):
                if self.tasks.get_task(inst.task_id).status not in self._NOT_STARTED | {TaskStatus.CANCELLED}:
                    raise WorkflowError(f"cannot rework: the later stage '{inst.stage_id}' has already started")
        order = [s for s in wf.topological_stages() if s.id in redo]
        clones: dict[str, int] = {}
        for s in order:
            task = self.tasks.create_task(
                run.project_id, f"Rework {n}: {s.name}",
                description=f"{s.description}\n\nRework loop {n} of workflow {wf.id} stage '{s.id}'. Reason recorded by a human: "
                            f"{note.strip()[:500] or '(none given)'}",
                priority=s.priority, acceptance_criteria=s.acceptance_criteria, deliverables=s.deliverables,
                approval_category=s.approval_category, assignee_agent_id=s.agent, actor=actor)
            clones[s.id] = task.id
            self.conn.execute("INSERT INTO workflow_run_stages (run_id,stage_id,task_id,max_retries,loop_no) VALUES (?,?,?,?,?)",
                              (run_id, f"{s.id}#{n}", task.id, s.max_retries if s.max_retries is not None else wf.max_retries, n))
        for sid, tid in clones.items():
            for dep in graph.get(sid, []):
                if dep in clones:
                    self.tasks.add_dependency(tid, clones[dep], actor)
        for tid in clones.values():
            self.tasks.submit(tid, actor)
        waiting = []
        for sid in downstream:                                  # the later stages now also wait for the re-check of this stage
            for inst in self._instances(run_id, sid):
                t = self.tasks.get_task(inst.task_id)
                if t.status in self._NOT_STARTED:
                    self.tasks.add_dependency(t.id, clones[base], actor)
                    if t.status in (TaskStatus.READY, TaskStatus.ASSIGNED):
                        self.tasks.transition(t.id, TaskStatus.BLOCKED, actor, f"auto-blocked: waiting for rework loop {n} of '{base}'")
                    waiting.append(inst.stage_id)
        return {"loop": n, "new_stages": [f"{sid}#{n}" for sid in clones], "later_stages_now_waiting": sorted(waiting)}

    @staticmethod
    def _ancestors_in(graph: dict[str, list[str]], sid: str) -> set[str]:
        out, todo = set(), list(graph.get(sid, []))
        while todo:
            d = todo.pop()
            if d not in out:
                out.add(d)
                todo.extend(graph.get(d, []))
        return out

    def _checkpoint(self, run_id: int, actor, label: str) -> None:
        snap = self.progress(run_id)
        self._event(run_id, "checkpoint", actor, label=label[:200], status=snap["status"], completed=snap["completed"],
                    total=snap["total"], stages=[{"stage": s["stage"], "status": s["status"], "attempts": s["attempts"]}
                                                 for s in snap["stages"]])

    def checkpoint(self, run_id: int, actor, label: str = "manual checkpoint") -> dict[str, Any]:
        """Record a snapshot of the run's progress (also written automatically after every recorded outcome). Pause/resume/restart
        recovery work from persisted state; checkpoints are the human-readable record of where a run stood."""
        run = self.get_run(run_id)
        self._authorize(run.project_id, actor, "workflow.execute")
        if not isinstance(label, str) or not label.strip() or len(label) > 200:
            raise ValidationFailed("a checkpoint label of 1-200 characters is required")
        with transaction(self.conn):
            self._checkpoint(run_id, actor, label.strip())
        return self.checkpoints(run_id)[-1]

    def checkpoints(self, run_id: int) -> list[dict]:
        return [{"at": e.at, "actor": e.actor, **e.details} for e in self.events_for(run_id) if e.event == "checkpoint"]

    # ---------------------------------------------------------- state / sync
    def _refresh(self, run_id: int) -> None:
        run = self.get_run(run_id)
        if run.status == RunStatus.RUNNING:
            self.tasks.refresh(run.project_id)
        self.sync_status(run_id)

    def sync_status(self, run_id: int) -> WorkflowRun:
        run = self.get_run(run_id)
        if run.status in (RunStatus.CANCELLED, RunStatus.PAUSED, RunStatus.INITIALIZED,
                          RunStatus.COMPLETED):
            return run
        tasks = [(self.tasks.get_task(s["task_id"]), s) for s in self._stages(run_id)]
        new = RunStatus.RUNNING
        live = [(t, s) for t, s in tasks if t.status != TaskStatus.CANCELLED]       # descoped (skipped) stages do not block completion
        if live and all(t.status == TaskStatus.COMPLETED for t, _ in live):
            new = RunStatus.COMPLETED
        elif any(t.status == TaskStatus.FAILED and s["attempts"] >= s["max_retries"] for t, s in tasks):
            new = RunStatus.FAILED
        if new != run.status:
            with transaction(self.conn):
                self._set_run_status(run_id, new)
                self._event(run_id, new.value, "system:workflow")
        return self.get_run(run_id)

    def on_task_changed(self, event) -> None:
        """EventManager hook: keep runs in sync when task statuses change."""
        if self._syncing:
            return
        run = self.run_for_task(event.payload.get("task_id", -1))
        if run is None:
            return
        self._syncing = True
        try:
            self._refresh(run.id)
        finally:
            self._syncing = False

    def progress(self, run_id: int) -> dict[str, Any]:
        run = self.sync_status(run_id)
        stages = []
        for st in self._stages(run_id):
            t = self.tasks.get_task(st["task_id"])
            stages.append({"stage": st["stage_id"], "task_id": t.id, "status": t.status.value,
                           "agent": t.assignee_agent_id, "attempts": st["attempts"],
                           "max_retries": st["max_retries"]})
        done = sum(1 for s in stages if s["status"] == "completed")
        return {"run_id": run_id, "status": run.status.value, "mode": run.mode,
                "completed": done, "total": len(stages),
                "percent": round(100 * done / len(stages)) if stages else 0, "stages": stages}
