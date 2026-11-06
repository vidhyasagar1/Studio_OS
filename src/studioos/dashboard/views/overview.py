import streamlit as st

from ..components.ui import demo_notice, table


def render(o) -> None:
    st.header("Studio Overview")
    demo_notice(o)
    rep = o.reports.studio_report()
    c = st.columns(6)
    c[0].metric("Agents (active/registered)", f"{rep['agents']['active']}/{rep['agents']['registered']}")
    c[1].metric("Projects", rep["projects"])
    open_tasks = sum(v for k, v in rep["tasks_by_status"].items() if k not in ("completed", "cancelled"))
    c[2].metric("Open tasks", open_tasks)
    c[3].metric("Pending approvals", rep["pending_approvals"])
    c[4].metric("Workflow runs", rep["workflow_runs"])
    c[5].metric("Audit entries", rep["audit_entries"])

    left, right = st.columns(2)
    with left:
        st.subheader("Tasks by status")
        if any(rep["tasks_by_status"].values()):
            st.bar_chart({k: v for k, v in rep["tasks_by_status"].items() if v})
        else:
            st.caption("No tasks yet.")
    with right:
        st.subheader("Execution lifecycle")
        ex = rep["executions"]
        st.caption("Scheduled, executed, AI-completed and verified are separate facts. "
                   "Registering an agent does not run anything.")
        table([{"stage": k.replace("_", " "), "count": v} for k, v in ex.items()])

    st.subheader("Next actions")
    nxt = o.scheduler.next_actions(limit=8)
    table([{"task": t.id, "title": t.title, "status": t.status.value, "priority": t.priority.value,
            "agent": t.assignee_agent_id, "due": t.due_date} for t in nxt], "No actionable tasks.")

    st.subheader("Recent activity")
    table([{"at": e.at, "actor": e.actor, "type": e.actor_type, "action": e.action,
            "entity": f"{e.entity_type}:{e.entity_id}"} for e in o.audit.recent(15)],
          "No activity recorded yet.")
