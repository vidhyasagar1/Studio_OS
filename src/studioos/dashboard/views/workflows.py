import streamlit as st

from ..components.ui import reads, page_header, select_obj, badge, need_actor, project_picker, run_action, table
from . import _run_outcomes


def render(o) -> None:
    page_header("Workflow Management")
    st.caption("Workflows generate and track tasks. Planning-only runs cannot start stages. "
               "Nothing paid or external is ever triggered.")
    project = project_picker(o, "wf_proj")
    if project is None:
        return
    actor = None
    with st.expander("Initialize a workflow run"):
        actor = need_actor(o)
        defs = o.workflow_registry.list()
        wf = select_obj("Workflow", defs, key="wf_def", format_func=lambda w: f"{w.id} v{w.version} ({len(w.stages)} stages)")
        mode = st.selectbox("Mode", ["planning_only", "manual_execution"], key="wf_mode")
        if st.button("Initialize run", key="wf_init") and actor and wf:
            if run_action(lambda: o.workflows.initialize(wf.id, project.id, actor, mode), "Run initialized"):
                st.rerun()
    st.subheader("Workflow templates")
    table([{"id": d.id, "version": d.version, "stages": len(d.stages), "name": d.name} for d in o.workflow_registry.list()])
    with st.expander("Workflow definitions: versions and administration"):
        _run_outcomes.definitions(o, actor or need_actor(o))
    runs = reads(o).workflow_runs(project.id)
    if not runs:
        st.info("No workflow runs for this project.")
        return
    run = select_obj("Run", runs, key="wf_run", format_func=lambda r: f"#{r.id} {r.workflow_id} [{r.status.value}]")
    prog = reads(o).workflow_progress(run.id)
    badge(prog["status"])
    st.caption(f"Mode: {prog['mode']}")
    st.progress(prog["percent"] / 100, text=f"{prog['completed']}/{prog['total']} stages completed")
    wf_def = o.workflow_registry.get(run.workflow_id)
    failed = [s["stage"] for s in prog["stages"] if s["status"] == "failed"]
    current = [s["stage"] for s in prog["stages"] if s["status"] in ("in_progress", "review", "assigned", "ready")]
    st.write("**Current stage(s):** " + (", ".join(current) or "none") + " · **Failed:** " + (", ".join(failed) or "none"))
    deps = {s.id: ", ".join(s.depends_on) for s in wf_def.stages}
    table([{"stage": s["stage"], "task": s["task_id"], "status": s["status"], "agent": s["agent"],
            "depends on": deps.get(s["stage"], ""),
            "recovery": ("retry available" if s["status"] == "failed" and s["attempts"] < s["max_retries"]
                         else "retries exhausted" if s["status"] == "failed" else ""),
            "attempts": f"{s['attempts']}/{s['max_retries']}"} for s in prog["stages"]])
    actor = need_actor(o)
    if actor:
        c = st.columns(5)
        ops = [("Start", lambda: o.workflows.start(run.id, actor)),
               ("Pause", lambda: o.workflows.pause(run.id, actor)),
               ("Resume", lambda: o.workflows.resume(run.id, actor)),
               ("Recover failed", lambda: o.workflows.recover(run.id, actor)),
               ("Cancel run", lambda: o.workflows.cancel(run.id, actor, "cancelled from dashboard"))]
        for col, (label, fn) in zip(c, ops):
            if col.button(label, key=f"wf_{label}"):
                if run_action(fn, f"{label}: done"):
                    st.rerun()
        other = "manual_execution" if run.mode == "planning_only" else "planning_only"
        if st.button(f"Switch mode to {other}", key="wf_switch"):
            if run_action(lambda: o.workflows.switch_mode(run.id, other, actor), "Mode changed"):
                st.rerun()
        stage = st.selectbox("Stage", [s["stage"] for s in prog["stages"]], key="wf_stage")
        appr = st.number_input("Approval id (gated stages)", min_value=0, step=1, key="wf_appr")
        sc = st.columns(3)
        if sc[0].button("Begin stage", key="wf_begin"):
            if run_action(lambda: o.workflows.begin_stage(run.id, stage, actor, int(appr) or None), "Stage started"):
                st.rerun()
        if sc[1].button("Mark stage failed", key="wf_fail"):
            if run_action(lambda: o.workflows.fail_stage(run.id, stage, actor, "marked failed in dashboard"), "Marked failed"):
                st.rerun()
        if sc[2].button("Retry stage", key="wf_retry"):
            if run_action(lambda: o.workflows.retry_stage(run.id, stage, actor), "Retried"):
                st.rerun()
    _run_outcomes.outcomes(o, run, prog, actor)
    st.subheader("Execution history")
    table([{"at": e.at, "event": e.event, "stage": e.stage_id, "actor": e.actor, "details": str(e.details)}
           for e in reversed(reads(o).workflow_events(run.id))])
