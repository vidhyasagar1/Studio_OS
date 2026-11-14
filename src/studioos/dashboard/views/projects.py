import streamlit as st

from ...core.exceptions import StudioOSError
from ...studio.projects import MODES, STAGES
from ...governance.project_access import ROLES
from . import _deletion
from ..components.ui import (reads, page_header, select_obj, badge, current_principal, demo_banner, md_escape, need_actor, operator_or_none, plain,
                             run_action, table, visible_projects)


def render(o) -> None:
    page_header("Projects")
    projects = visible_projects(o)
    rows = []
    for p in projects:
        counts = o.reports.project_report(p.id, principal=current_principal(o))["tasks_by_status"]
        rows.append({"id": p.id, "name": p.name, "status": p.status, "genre": p.genre, "platform": p.platform,
                     "engine": p.engine, "stage": p.production_stage, "mode": p.execution_mode, "demo": p.is_demo,
                     "tasks": sum(counts.values()), "completed": counts["completed"],
                     "health": reads(o).project_health(p.id)["health"],
                     "approved budget": p.approved_budget, "created": p.created_at})
    table(rows, "No projects yet.")

    with st.expander("Create project"):
        actor = need_actor(o)
        with st.form("new_project"):
            name = st.text_input("Name", key="np_name")
            desc = st.text_area("Description", key="np_desc")
            genre = st.text_input("Game genre", value="RPG", key="np_genre")

            def create():
                # product path: members-only from the start, the creator becomes the project owner
                o.projects.create_project(name, desc, actor, genre=genre)

            if st.form_submit_button("Create") and actor:
                if run_action(create, "Project created"):
                    st.rerun()
    if not projects:
        return
    p = select_obj("Open project", projects, key="pj_sel", format_func=lambda x: f"#{x.id} {x.name}")
    demo_banner(p)
    st.subheader(md_escape(p.name))
    badge(p.status)
    plain(p.description, "(no description)")
    rep = o.reports.project_report(p.id, principal=current_principal(o))
    c = st.columns(3)
    c[0].metric("Open tasks", sum(v for k, v in rep["tasks_by_status"].items() if k not in ("completed", "cancelled")))
    c[1].metric("Overdue", len(rep["overdue"]))
    c[2].metric("Workflow runs", len(rep["workflows"]))
    for w in rep["workflows"]:
        st.progress(w["percent"] / 100, text=f"Run #{w['run_id']} {w['status']} ({w['mode']}): "
                                              f"{w['completed']}/{w['total']} stages")
    st.write(f"**Genre:** {md_escape(p.genre or '-')} · **Platform:** {md_escape(p.platform)} · "
             f"**Engine:** {md_escape(p.engine)} · **Stage:** {md_escape(p.production_stage)} · "
             f"**Execution mode:** {md_escape(p.execution_mode)}")
    h = reads(o).project_health(p.id)
    st.write(f"**Health:** {h['health']} " + ("- " + md_escape("; ".join(h["reasons"]), 400) if h["reasons"] else ""))
    st.subheader("Milestones")
    table([m.model_dump() for m in reads(o).milestones(p.id)], "No milestones yet.")
    _deletion.milestone_controls(o, reads(o).milestones(p.id), operator_or_none(o))
    st.subheader("Team (agents with open tasks in this project)")
    table(o.insights.project_agents(p.id, current_principal(o)), "No agents are assigned to open tasks.")
    st.subheader("Access control")
    if p.access_mode == "open":
        st.warning("This project is OPEN (legacy): any operator with the global permission can act on it. "
                   "A project owner or the studio owner can switch it to members-only.")
    else:
        st.caption("Members-only: explicit membership is required. Studio administration is separate from membership.")
    table([{"operator": m.operator, "role": m.role, "added by": m.added_by, "since": m.added_at}
           for m in reads(o).members(p.id)], "No members.")
    actor = operator_or_none(o)
    if actor:
        with st.expander("Manage access (project admin/owner or studio owner)"):
            names = [x.name for x in o.identity.list_operators() if x.active]
            who = st.selectbox("Operator", names, key="ac_who")
            role = st.selectbox("Role", ROLES, index=ROLES.index("viewer"), key="ac_role")
            c = st.columns(4)
            if c[0].button("Add member", key="ac_add"):
                if run_action(lambda: o.access.add_member(p.id, who, role, actor), "Member added (audited)"):
                    st.rerun()
            if c[1].button("Change role", key="ac_role_btn"):
                if run_action(lambda: o.access.set_role(p.id, who, role, actor), "Role changed (audited)"):
                    st.rerun()
            if c[2].button("Remove member", key="ac_rm"):
                if run_action(lambda: o.access.remove_member(p.id, who, actor), "Member removed (audited)"):
                    st.rerun()
            other = "members" if p.access_mode == "open" else "open"
            if c[3].button(f"Switch to {other}", key="ac_mode"):
                if run_action(lambda: o.access.set_access_mode(p.id, other, actor), "Access mode changed (audited)"):
                    st.rerun()
            table(reads(o).membership_history(p.id), "No membership history.")
    if actor:
        with st.expander("Edit project profile"):
            g = st.text_input("Genre", value=p.genre, key="pe_genre")
            d = st.text_area("Description", value=p.description, key="pe_desc")
            stage = st.selectbox("Production stage", STAGES, index=STAGES.index(p.production_stage)
                                 if p.production_stage in STAGES else 0, key="pe_stage")
            if st.button("Save profile", key="pe_save"):
                if run_action(lambda: o.projects.update_profile(p.id, actor, genre=g, description=d,
                                                                production_stage=stage), "Profile saved"):
                    st.rerun()
        with st.expander("Add milestone"):
            mn = st.text_input("Milestone name", key="ms_name")
            md = st.text_input("Due date (YYYY-MM-DD, optional)", key="ms_due")
            if st.button("Add milestone", key="ms_add"):
                if run_action(lambda: o.projects.add_milestone(p.id, mn, actor, md or None), "Milestone added"):
                    st.rerun()
        with st.expander("Execution mode (supervised/bounded_local need an owner)"):
            st.caption("planning_only: plans and drafts only. supervised: a human triggers each run. "
                       "bounded_local: unattended local runs, one task per tick, still gated. No unrestricted mode exists.")
            mode = st.selectbox("Mode", MODES, index=MODES.index(p.execution_mode), key="pe_mode")
            if mode != p.execution_mode and st.button("Apply mode", key="pe_mode_apply"):
                if run_action(lambda: o.projects.set_execution_mode(p.id, mode, actor), "Mode changed (audited)"):
                    st.rerun()
        new = st.selectbox("Set status", ["active", "on_hold", "archived"],
                           index=["active", "on_hold", "archived"].index(p.status), key="pj_status")
        if new != p.status and st.button("Apply status", key="pj_apply"):
            if run_action(lambda: o.tasks.set_project_status(p.id, new, actor), "Status updated"):
                st.rerun()
    st.subheader("Delete project")
    st.caption("Needs project admin or owner. Shows exactly what is removed and what must stay, and asks you to type the project name.")
    _deletion.project_controls(o, p, operator_or_none(o))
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
    builds = o.reads(current_principal(o)).unity_builds(p.id)
    table([b.model_dump() for b in builds], "No build records. A build is only recorded with evidence.")

