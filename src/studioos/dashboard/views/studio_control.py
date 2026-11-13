"""Scheduler and Studio Director: planning, workflow creation/execution, scheduler preview, assignments, failure inspection,
retry, resume and cancellation. Every control calls an application service; authorization, approvals and policy are
enforced there (a denial is shown as an error)."""
import streamlit as st

from ...core.exceptions import StudioOSError

from ..components.ui import reads, page_header, select_obj, badge, current_principal, md_escape, need_actor, plain, project_picker, run_action, table
from . import _director_plans


def render(o) -> None:
    page_header("Scheduler and Studio Director")
    st.caption("The Director plans from keyword rules (no AI model). The scheduler runs one eligible task at a time, "
               "only inside the project's execution mode, under every approval gate; output goes to human review.")
    project = project_picker(o, "sc_proj")
    if project is None:
        return
    actor = need_actor(o)
    st.write(f"**Execution mode:** {md_escape(project.execution_mode)} · **Access:** {md_escape(project.access_mode)}")
    tabs = st.tabs(["Plan and workflow", "Stored plans", "Scheduler", "Execution history", "Assignments", "Failures and recovery"])
    with tabs[0]:
        _plan(o, project, actor)
    with tabs[1]:
        _director_plans.render(o, project, actor)
    with tabs[2]:
        _scheduler(o, project, actor)
    with tabs[3]:
        _history(o, project)
    with tabs[4]:
        _assignments(o, project, actor)
    with tabs[5]:
        _recovery(o, project, actor)


def _plan(o, project, actor) -> None:
    objective = st.text_area("Objective", key="sc_obj", help="1-2000 characters; keyword rules pick a workflow.")
    defs = [d.id for d in o.workflow_registry.list()]
    wf = st.selectbox("Workflow", ["(recommend from objective)"] + defs, key="sc_wf")
    c = st.columns(3)
    narrative = c[0].checkbox("Has narrative", value=True, key="sc_narr")
    audio = c[1].checkbox("Has audio", value=True, key="sc_audio")
    rate = c[2].number_input("Hourly rate for a cost proposal (0 = none)", min_value=0.0, step=5.0, key="sc_rate")
    state_key = f"sc_plan_{project.id}"
    if st.button("Preview plan (creates nothing)", key="sc_preview"):
        params = {"has_narrative": narrative, "has_audio": audio}
        if rate > 0:
            params["hourly_rate"] = rate
        try:
            st.session_state[state_key] = o.director.plan_objective(
                project.id, objective, None if wf.startswith("(") else wf, params, principal=current_principal(o))
        except StudioOSError as e:           # a planning refusal is shown, not a crash
            st.error(md_escape(e, 500))
    plan = st.session_state.get(state_key)
    if plan is not None:
        st.write(f"**Workflow {md_escape(plan.workflow_id)} v{md_escape(plan.workflow_version)}** - "
                 + md_escape("; ".join(plan.chosen_because), 400))
        st.caption(f"Planner: {md_escape(plan.planner)}. Rough size {plan.estimated_hours:g} placeholder hours"
                   + (f", proposed cost {plan.proposed_cost:,.2f}" if plan.proposed_cost is not None else "")
                   + " (not a forecast; nothing is committed).")
        for b in plan.blockers:
            st.error("Blocker: " + md_escape(b))
        for a in plan.approvals_required:
            st.warning("Needs approval: " + md_escape(a))
        table([{"stage": t.stage_id, "agent": t.agent_id, "agent ready": t.agent_ready, "skipped": t.skipped,
                "depends on": ", ".join(t.depends_on), "needs approval": t.requires_approval or "",
                "hours": t.estimated_hours} for t in plan.tasks])
        collab = o.director.collaboration_map(plan)
        with st.expander("Who hands what to whom"):
            table([{"stage": k, "agent": v["agent"], "receives from": ", ".join(v["receives_from"]),
                    "deliverables received": "; ".join(v["handoff_deliverables"])} for k, v in collab.items()])
        for r in plan.recommendations:
            st.write("- " + md_escape(r))
        if plan.context_refs:
            st.caption("Project memory used as context: " + md_escape(", ".join(plan.context_refs), 400))
        if actor:
            mode = st.selectbox("Run mode", ["planning_only", "manual_execution"], key="sc_mode")
            if st.button("Create workflow from this plan", key="sc_create"):
                if run_action(lambda: o.director.instantiate(plan, actor, mode), "Workflow created"):
                    st.session_state.pop(state_key, None)
                    st.rerun()
    st.subheader("Workflow runs")
    runs = reads(o).workflow_runs(project.id)
    table([{"run": r.id, "workflow": r.workflow_id, "status": r.status.value, "mode": r.mode} for r in runs],
          "No workflow runs for this project.")
    if runs and actor:
        run = select_obj("Run", runs, key="sc_run", format_func=lambda r: f"#{r.id} {r.workflow_id} [{r.status.value}]")
        prog = reads(o).workflow_progress(run.id)
        st.progress(prog["percent"] / 100, text=f"{prog['completed']}/{prog['total']} stages completed")
        ops = [("Start", lambda: o.workflows.start(run.id, actor)), ("Pause", lambda: o.workflows.pause(run.id, actor)),
               ("Resume", lambda: o.workflows.resume(run.id, actor)),
               ("Recover failed stages", lambda: o.workflows.recover(run.id, actor)),
               ("Cancel run", lambda: o.workflows.cancel(run.id, actor, "cancelled from the dashboard")),
               ("File approval requests", lambda: o.director.prepare_approval_requests(run.id))]
        cols = st.columns(len(ops))
        for col, (label, fn) in zip(cols, ops):
            if col.button(label, key=f"sc_op_{label}"):
                if run_action(fn, f"{label}: done"):
                    st.rerun()


def _scheduler(o, project, actor) -> None:
    items = o.scheduler.preview(project.id, principal=current_principal(o))
    eligible = [i for i in items if i["eligible"]]
    blocked = [i for i in items if not i["eligible"]]
    st.subheader(f"Eligible ({len(eligible)})")
    table([{"task": i["task_id"], "title": i["title"], "approval used": i["approval_id"]} for i in eligible],
          "Nothing is eligible right now.")
    st.subheader(f"Blocked or not schedulable ({len(blocked)})")
    table([{"task": i["task_id"], "title": i["title"], "why": i["reason"]} for i in blocked], "Nothing is blocked.")
    st.caption("This preview is read-only. 'Run' executes ONE task with the chosen provider; deterministic output is canned "
               "and claude_assisted waits for a human to paste and attest a real result.")
    if actor:
        provider = st.selectbox("Provider", ["deterministic", "claude_assisted"], key="sc_provider")
        if st.button("Run the next eligible task", key="sc_run_next"):
            def go():
                res = o.scheduler.run(project.id, actor, provider=provider, limit=1)
                st.write(md_escape(res["results"], 500))
            if run_action(go, "Scheduler finished"):
                st.rerun()
    if actor:
        st.subheader("Bounded local autonomy")
        if project.execution_mode == "bounded_local":
            st.caption("This project is in bounded_local mode (set by an owner). One step runs ONE eligible task with a local provider "
                       "under every normal gate; the output still waits for human review. There is no background loop.")
            conf = st.checkbox("I understand this runs one eligible task now", key="sc_tick_ok")
            if st.button("Run one bounded autonomous step", key="sc_tick", disabled=not conf):
                def tick():
                    o.audit.log(actor, "scheduler.autonomous_tick_requested", "project", str(project.id), category="workflow",
                                project_id=project.id)
                    st.write(md_escape(o.scheduler.autonomous_tick(project.id)["results"], 500))
                if run_action(tick, "Step finished"):
                    st.rerun()
        else:
            st.caption(f"Autonomous steps are off: the project's execution mode is '{md_escape(project.execution_mode)}'. "
                       "Only an owner can set bounded_local (Projects page).")
    st.subheader("Next actions across the studio")
    table([{"task": t.id, "project": t.project_id, "title": t.title, "status": t.status.value,
            "agent": t.assignee_agent_id} for t in o.insights.next_actions(current_principal(o), limit=10)], "No actionable tasks.")


def _history(o, project) -> None:
    st.subheader("Scheduler decisions")
    table([{"at": d.at, "task": d.task_id, "decision": d.decision, "reason": d.reason}
           for d in reads(o).scheduler_decisions(project.id, limit=50)], "The scheduler has not evaluated anything yet.")
    st.subheader("Executions")
    rows = []
    for t in o.tasks.list_tasks(project_id=project.id, principal=current_principal(o)):
        for e in reads(o).task_executions(t.id):
            rows.append({"execution": e.id, "task": t.id, "agent": e.agent_id, "provider": e.provider,
                         "status": e.status.value, "AI executed (attested)": e.ai_executed, "verified": e.verified,
                         "error": e.error[:120]})
    table(rows, "No executions recorded for this project.")


def _assignments(o, project, actor) -> None:
    tasks = [t for t in o.tasks.list_tasks(project_id=project.id, principal=current_principal(o)) if t.status.value not in ("completed", "cancelled")]
    table([{"task": t.id, "title": t.title, "status": t.status.value, "agent": t.assignee_agent_id} for t in tasks],
          "No open tasks.")
    if not (actor and tasks):
        return
    t = select_obj("Task", tasks, key="sc_as_task", format_func=lambda x: f"#{x.id} {x.title}"[:90])
    agents = [a.id for a in o.agents.list()]
    agent = st.selectbox("Agent", agents, key="sc_as_agent")
    reason = st.text_input("Reason (required when reassigning)", key="sc_as_reason")
    if st.button("Assign / reassign", key="sc_as_go"):
        fn = (lambda: o.tasks.reassign(t.id, agent, actor, reason)) if t.assignee_agent_id else \
             (lambda: o.tasks.assign(t.id, agent, actor))
        if run_action(fn, "Assignment saved"):
            st.rerun()


def _recovery(o, project, actor) -> None:
    from ...core.models import TaskStatus
    R = o.reads(current_principal(o))              # backend-enforced project visibility
    rep = R.failure_report(project.id)
    st.subheader("Failed tasks")
    table(rep["failed_tasks"], "No failed tasks.")
    st.subheader("Stalled tasks")
    table(rep["stalled"], "No stalled tasks.")
    st.subheader("Partial work (started, no recorded outcome)")
    table(R.partial_work(project.id), "No partial work detected.")
    candidates = (o.tasks.list_tasks(project_id=project.id, status=TaskStatus.FAILED, principal=current_principal(o))
                  + o.tasks.list_tasks(project_id=project.id, status=TaskStatus.IN_PROGRESS, principal=current_principal(o)))
    if candidates:
        t = select_obj("Inspect a task", candidates, key="sc_rc_task",
                         format_func=lambda x: f"#{x.id} {x.title} [{x.status.value}]"[:90])
        info = R.inspect_failed_task(t.id)
        badge(info["status"])
        st.write("**Advice:** " + md_escape(info["advice"], 400) + f" · retries left: {info['retries_left']}")
        table(info["failures"], "No failures recorded.")
        table(info["executions"], "No executions.")
        if actor:
            reason = st.text_input("Reason", key="sc_rc_reason")
            confirm = st.checkbox("I verified the earlier attempt did NOT already take effect", key="sc_rc_confirm")
            c = st.columns(3)
            if c[0].button("Retry / resume", key="sc_rc_resume"):
                if run_action(lambda: o.recovery.resume(t.id, actor, reason, confirm_not_executed=confirm),
                              "Recovery action recorded"):
                    st.rerun()
            if c[1].button("Cancel task", key="sc_rc_cancel"):
                if run_action(lambda: o.recovery.cancel_task(t.id, actor, reason), "Task cancelled"):
                    st.rerun()
    st.subheader("Checkpoints")
    cps = R.checkpoints(project.id, limit=20)
    table([{"id": c["id"], "label": c["label"], "task": c["task_id"], "at": c["at"],
            "valid": R.validate_checkpoint(c["id"])["valid"]} for c in cps], "No checkpoints recorded.")
    plain("A checkpoint is a record for people and tools; StudioOS never resumes partial work automatically.")
