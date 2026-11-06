import streamlit as st

from ...core.exceptions import StudioOSError
from ..components.ui import (badge, demo_banner, md_escape, need_actor, operator_or_none, plain,
                             run_action, table)


def render(o) -> None:
    st.header("Projects")
    projects = o.tasks.list_projects()
    rows = []
    for p in projects:
        counts = o.reports.project_report(p.id)["tasks_by_status"]
        rows.append({"id": p.id, "name": p.name, "status": p.status, "demo": p.is_demo,
                     "tasks": sum(counts.values()), "completed": counts["completed"],
                     "approved budget": p.approved_budget, "created": p.created_at})
    table(rows, "No projects yet.")

    with st.expander("Create project"):
        actor = need_actor(o)
        with st.form("new_project"):
            name = st.text_input("Name", key="np_name")
            desc = st.text_area("Description", key="np_desc")
            if st.form_submit_button("Create") and actor:
                if run_action(lambda: o.tasks.create_project(name, desc, actor=actor), "Project created"):
                    st.rerun()
    if not projects:
        return
    p = st.selectbox("Open project", projects, key="pj_sel", format_func=lambda x: f"#{x.id} {x.name}")
    demo_banner(p)
    st.subheader(md_escape(p.name))
    badge(p.status)
    plain(p.description, "(no description)")
    rep = o.reports.project_report(p.id)
    c = st.columns(3)
    c[0].metric("Open tasks", sum(v for k, v in rep["tasks_by_status"].items() if k not in ("completed", "cancelled")))
    c[1].metric("Overdue", len(rep["overdue"]))
    c[2].metric("Workflow runs", len(rep["workflows"]))
    for w in rep["workflows"]:
        st.progress(w["percent"] / 100, text=f"Run #{w['run_id']} {w['status']} ({w['mode']}): "
                                              f"{w['completed']}/{w['total']} stages")
    actor = operator_or_none(o)
    if actor:
        new = st.selectbox("Set status", ["active", "on_hold", "archived"],
                           index=["active", "on_hold", "archived"].index(p.status), key="pj_status")
        if new != p.status and st.button("Apply status", key="pj_apply"):
            if run_action(lambda: o.tasks.set_project_status(p.id, new, actor), "Status updated"):
                st.rerun()
    st.subheader("Unity (read-only inspection)")
    st.caption("Inspects a Unity project folder without modifying it. Nothing here builds a game. "
               "Paths must be absolute and inside the configured Unity roots (STUDIOOS_UNITY_ROOTS).")
    path = st.text_input("Unity project path", value=p.unity_path or str(o.settings.unity_project_path or ""),
                         key="pj_unity")
    if st.button("Validate Unity project", key="pj_validate") and path.strip():
        try:
            rep_u = o.unity_validate(path.strip())   # confined to allowed Unity roots
            st.markdown(f"**{'Valid' if rep_u.valid else 'Invalid'}** - {md_escape(rep_u.path)}")
            table([{"severity": i.severity, "message": i.message} for i in rep_u.issues],
                  "No issues found.")
            if rep_u.valid:
                st.json(o.unity_inspect(path.strip()))
        except StudioOSError as e:
            st.error(md_escape(e, 500))
    builds = o.unity.builds(p.id)
    table([b.model_dump() for b in builds], "No build records. A build is only recorded with evidence.")

