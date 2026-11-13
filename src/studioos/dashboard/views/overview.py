import streamlit as st

from ..components.ui import current_principal, demo_notice, md_escape, table, visible_projects


def render(o) -> None:
    ov = o.insights.overview(current_principal(o))
    st.header(md_escape(ov["studio_name"]))
    st.caption("Studio overview. Every figure is computed from stored records; nothing is estimated or invented.")
    demo_notice(o)

    c = st.columns(6)
    c[0].metric("Active projects", len(ov["active_projects"]))
    c[1].metric("Total tasks", ov["total_tasks"])
    c[2].metric("Completed", ov["completed_tasks"])
    c[3].metric("Blocked", ov["blocked_tasks"])
    c[4].metric("Pending approvals", ov["pending_approvals"])
    b = ov["budget"]
    c[5].metric("Budget utilization", "n/a" if b["utilization_pct"] is None else f"{b['utilization_pct']}%",
                help="(actual + reserved) / approved budget across projects. n/a until a budget is approved.")

    st.subheader("Production warnings")
    if ov["warnings"]:
        for w in ov["warnings"]:
            {"high": st.error, "medium": st.warning}.get(w["level"], st.info)(md_escape(w["text"], 400))
    else:
        st.success("No warnings.")

    st.subheader("Project health")
    rows = [{"project": f"#{p.id} {p.name}", "health": ov["health"][p.id]["health"],
             "tasks": ov["health"][p.id]["total"], "completed": ov["health"][p.id]["completed"],
             "blocked": ov["health"][p.id]["blocked"], "why": "; ".join(ov["health"][p.id]["reasons"]) or "-"}
            for p in visible_projects(o)]
    table(rows, "No projects yet. Create one on the Projects page.")

    left, right = st.columns(2)
    with left:
        st.subheader("Recent decisions")
        table(ov["recent_decisions"], "No approval decisions yet.")
    with right:
        st.subheader("Recent audit events")
        table([{"at": e.at, "actor": e.actor, "verified": bool(e.actor_verified), "action": e.action,
                "result": e.result, "project": e.project_id} for e in ov["recent_audit"]],
              "No activity recorded yet.")
    nxt = o.insights.next_actions(current_principal(o), limit=8)
    st.subheader("Next actions")
    table([{"task": t.id, "title": t.title, "status": t.status.value, "priority": t.priority.value,
            "agent": t.assignee_agent_id, "due": t.due_date} for t in nxt], "No actionable tasks.")
