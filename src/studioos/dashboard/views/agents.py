import streamlit as st

from ...core.models import AgentStatus
from ..components.ui import page_header, current_principal, select_obj, badge, demo_notice, md_escape, need_actor, plain, run_action, table
from . import _messages


def render(o) -> None:
    page_header("Agent Workforce")
    st.caption("An agent is a registered role definition (mission, permissions, instructions). "
               "It is not a running AI; work is executed through the Execution flow and attributed honestly.")
    demo_notice(o)
    agents = o.agents.list()
    if not agents:
        st.info("No agent definitions loaded. Check the agents directory in Settings.")
    c1, c2 = st.columns(2)
    dept = c1.selectbox("Department", ["All"] + sorted({a.department for a in agents}), key="ag_dept")
    stat = c2.selectbox("Status", ["All", "active", "inactive"], key="ag_stat")
    shown = [a for a in agents if (dept == "All" or a.department == dept)
             and (stat == "All" or a.status.value == stat)]
    rows = {r["id"]: r for r in o.insights.workforce(current_principal(o))}
    table([{"id": a.id, "name": a.name, "role": a.role, "department": a.department, "state": rows[a.id]["state"],
            "current task": rows[a.id]["current_task"], "open tasks": rows[a.id]["open_tasks"],
            "last execution": rows[a.id]["last_execution"], "executions": rows[a.id]["executions"],
            "runs real AI": rows[a.id]["runs_real_ai"]} for a in shown])
    st.caption("'Runs real AI' is always False: agents are definitions executed through providers; no model is called "
               "autonomously. Provider availability is under Reports and Settings.")
    if not shown:
        return
    sel = select_obj("Agent", shown, format_func=lambda a: f"{a.name} ({a.id})", key="ag_sel")
    st.subheader(md_escape(sel.name))
    badge(sel.status.value)
    st.caption(f"Lifecycle state: {rows[sel.id]['state']}")
    st.markdown("**Mission:** " + md_escape(sel.mission, 600))
    cols = st.columns(3)
    cols[0].markdown("**Responsibilities**\n" + "\n".join(f"- {md_escape(x)}" for x in sel.responsibilities))
    cols[1].markdown("**Required inputs**\n" + "\n".join(f"- {md_escape(x)}" for x in sel.required_inputs))
    cols[2].markdown("**Expected outputs**\n" + "\n".join(f"- {md_escape(x)}" for x in sel.expected_outputs))
    st.markdown("**Acceptance criteria**\n" + "\n".join(f"- {md_escape(x)}" for x in sel.acceptance_criteria))
    st.markdown("**Capabilities:** " + ", ".join(f"`{c}`" for c in sel.capabilities))
    st.markdown("**Permissions:** " + ", ".join(f"`{p}`" for p in sel.permissions))
    st.caption("Agents can never hold purchase, publish, delete, release, protected-branch or approval permissions.")
    with st.expander("Execution history"):
        hist = o.conn.execute("SELECT id,task_id,provider,status,ai_executed,verified,created_at FROM executions "
                              "WHERE agent_id=? ORDER BY id DESC LIMIT 25", (sel.id,)).fetchall()
        table([dict(r) for r in hist], "This agent has never been executed.")
    with st.expander("Messages (read-only)"):
        _messages.render(o, sel)
    with st.expander("Provider status"):
        table(o.insights.provider_status())
    with st.expander("Instructions"):
        plain(sel.instructions)
    actor = need_actor(o)
    if actor:
        c1, c2 = st.columns(2)
        if c1.button("Pause", key="ag_pause"):
            if run_action(lambda: o.agents.pause(sel.id, actor), f"{sel.id} paused"):
                st.rerun()
        if c2.button("Resume", key="ag_resume"):
            if run_action(lambda: o.agents.resume(sel.id, actor), f"{sel.id} resumed"):
                st.rerun()
        if sel.status == AgentStatus.ACTIVE:
            if st.button("Deactivate", key="ag_off"):
                if run_action(lambda: o.agents.deactivate(sel.id, actor), f"{sel.id} deactivated"):
                    st.rerun()
        elif st.button("Activate", key="ag_on"):
            if run_action(lambda: o.agents.activate(sel.id, actor), f"{sel.id} activated"):
                st.rerun()
