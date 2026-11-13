"""Reports and Settings: persisted-data reports, release readiness, provider status and system configuration."""
import streamlit as st

from ..components.ui import reads, page_header, current_principal, md_escape, project_picker, table
from . import quality, settings


def render(o) -> None:
    page_header("Reports and Settings")
    tabs = st.tabs(["Progress", "Agent execution", "QA", "Budget", "Release readiness", "Providers", "System"])
    with tabs[0]:
        _progress(o)
    with tabs[1]:
        _agents(o)
    with tabs[2]:
        quality.render(o)
    with tabs[3]:
        _budget(o)
    with tabs[4]:
        _release(o)
    with tabs[5]:
        _providers(o)
    with tabs[6]:
        settings.render(o)


def _progress(o) -> None:
    project = project_picker(o, "rp_proj")
    if project is None:
        return
    rep = reads(o).director_report(project.id)
    st.subheader("Tasks by status")
    table([{"status": k, "count": v} for k, v in rep["tasks_by_status"].items()], "No tasks.")
    st.subheader("Workflow runs")
    table([{k: v for k, v in r.items() if not isinstance(v, (list, dict))} for r in rep["runs"]], "No workflow runs.")
    st.subheader("Decisions waiting for a human")
    table(rep["escalations"], "Nothing is waiting.")
    st.subheader("Blockers")
    table(rep["blockers"], "No blockers.")
    for r in rep["recommendations"]:
        st.write("- " + md_escape(r))
    st.subheader("Failures and recovery")
    table(rep["failures"].get("failed_tasks", []), "No failed tasks.")


def _agents(o) -> None:
    st.caption("From stored state. 'Executions' counts recorded execution attempts, not live AI activity; no agent runs "
               "autonomously.")
    table([{k: v for k, v in r.items() if k != "capabilities"} for r in o.insights.workforce(current_principal(o))], "No agents loaded.")


def _budget(o) -> None:
    project = project_picker(o, "rp_budget")
    if project is None:
        return
    f = reads(o).finance(project.id)
    c = st.columns(5)
    c[0].metric("Approved", f["approved"])
    c[1].metric("Planned (proposed)", f["planned"])
    c[2].metric("Committed (reserved)", f["committed"])
    c[3].metric("Actual", f["actual"])
    c[4].metric("Available", f["available"])
    table([{"category": k, **v} for k, v in f["categories"].items()], "No category activity.")


def _release(o) -> None:
    project = project_picker(o, "rp_release")
    if project is None:
        return
    R = o.reads(current_principal(o))              # backend-enforced project visibility
    plans = R.releases(project.id)
    if not plans:
        st.info("No release plan exists for this project.")
    for p in plans:
        r = R.release_readiness(p.id)
        st.subheader(f"Release {md_escape(p.version)} - {p.status}")
        (st.success if r["ready"] else st.error)("Ready" if r["ready"] else f"{len(r['blockers'])} blocker(s)")
        for b in r["blockers"]:
            st.write("- " + md_escape(b))
    st.subheader("Quality gates")
    table([{"gate": g.gate_type, "status": g.status, "evaluated by": g.evaluated_by, "at": g.evaluated_at}
           for g in R.quality_status(project.id)])


def _providers(o) -> None:
    st.caption("Provider availability as reported by each provider. Only deterministic (local) and human-attested "
               "claude_assisted can run; external API and local model are disabled/unconfigured.")
    table(o.insights.provider_status())
    u = o.unity_runner.status()
    st.subheader("Unity execution")
    table([{"setting": k, "value": v} for k, v in u.items()])
