"""Delete / archive / reset controls. Pure presentation: every rule (who may delete, what blocks, what is kept) lives in
`studio/deletion.py` and is enforced there; these dialogs only show its inventory and pass the typed confirmation back."""
import streamlit as st

from ...core.exceptions import StudioOSError
from ..components.ui import current_principal, md_escape, run_action, table


def _counts(title: str, data: dict) -> None:
    if data:
        st.markdown(f"**{title}**")
        st.text(", ".join(f"{v} {k}" for k, v in data.items()))


def _forget(*keys: str) -> None:
    for k in keys:
        st.session_state.pop(k, None)
        st.session_state.pop(f"_sel_{k}", None)


# ------------------------------------------------------------------------------------------------------------- project
@st.dialog("Delete project")
def _project_dialog(o, project_id: int) -> None:
    actor = current_principal(o)
    try:
        inv = o.deletion.project_inventory(project_id, actor)
    except StudioOSError as e:
        st.error(md_escape(e, 500))
        return
    name = inv["project"]["name"]
    st.warning(f"You are about to delete project **{md_escape(name, 120)}** (#{project_id}). This cannot be undone.")
    _counts("Will be removed", inv["will_remove"])
    _counts("History that must stay (append-only; hidden from every view)", inv["will_retain"])
    if inv["outcome"] != "removed":
        st.caption("Because that history still references the project, it is kept as a hidden, scrubbed record "
                   "(name, description and members removed). Who deleted it, when and why is recorded in the audit log.")
    if inv["shared_paths"]:
        st.info("Shared files: " + "; ".join(f"{md_escape(s['path'], 120)} (also used by project {s['other_projects']})"
                                            for s in inv["shared_paths"]) + ". Registrations of other projects and files on disk are not changed.")
    st.caption(inv["files"])
    for b in inv["blockers"]:
        st.error(md_escape(b, 300))
    typed = st.text_input("Type the exact project name to confirm", key="del_pj_name")
    reason = st.text_input("Reason (recorded in the audit log)", key="del_pj_reason")
    c1, c2 = st.columns(2)
    with c1:
        if st.button("Delete project permanently", key="del_pj_confirm", disabled=bool(inv["blockers"])):
            if run_action(lambda: o.deletion.delete_project(project_id, actor, confirm_name=typed, reason=reason), "Project deleted (audited)"):
                _forget("pj_sel", "del_pj_name", "del_pj_reason")
                st.rerun()
    with c2:
        if inv["will_remove"] or inv["will_retain"]:
            if st.button("Archive instead (keeps everything)", key="del_pj_archive"):
                if run_action(lambda: o.tasks.set_project_status(project_id, "archived", actor), "Project archived"):
                    st.rerun()


def project_controls(o, project, actor) -> None:
    if actor is None:
        return
    if st.button("Delete project…", key="del_pj_open", help="Shows exactly what would be removed and asks for confirmation."):
        _project_dialog(o, project.id)


# ---------------------------------------------------------------------------------------------------------------- task
@st.dialog("Delete task")
def _task_dialog(o, task_id: int) -> None:
    actor = current_principal(o)
    try:
        inv = o.deletion.task_inventory(task_id, actor)
    except StudioOSError as e:
        st.error(md_escape(e, 500))
        return
    t = inv["task"]
    st.warning(f"You are about to delete task **#{t['id']} {md_escape(t['title'], 120)}** (status: {t['status']}). This cannot be undone.")
    _counts("Will be removed with it", inv["will_remove"])
    _counts("History that stays (append-only)", inv["history_that_stays"])
    if inv["outcome"] != "removed":
        st.caption("Because that history references the task, it is kept as a hidden, scrubbed record. The deletion is audited.")
    for b in inv["blockers"]:
        st.error(md_escape(b, 300))
    ack = st.checkbox("I understand this task will be deleted", key="del_tk_ack")
    reason = st.text_input("Reason (recorded in the audit log)", key="del_tk_reason")
    c1, c2 = st.columns(2)
    with c1:
        if st.button("Delete task permanently", key="del_tk_confirm", disabled=bool(inv["blockers"])):
            if run_action(lambda: o.deletion.delete_task(task_id, actor, confirm=bool(ack), reason=reason), "Task deleted (audited)"):
                _forget("tk_sel", "del_tk_ack", "del_tk_reason")
                st.rerun()
    with c2:
        if inv["can_archive_instead"] and st.button("Archive instead (keeps the record)", key="del_tk_archive"):
            if run_action(lambda: o.tasks.archive_task(task_id, actor, reason or "archived instead of deleted"), "Task archived"):
                st.rerun()


def task_controls(o, task, actor) -> None:
    if actor is None:
        return
    if st.button("Delete task…", key="del_tk_open", help="Shows what would be removed and asks for confirmation."):
        _task_dialog(o, task.id)


# ------------------------------------------------------------------------------------------- release plans, milestones
@st.dialog("Delete")
def _simple_dialog(o, kind: str, ident: int, label: str) -> None:
    actor = current_principal(o)
    st.warning(f"You are about to delete {kind} **{md_escape(label, 120)}**. This cannot be undone.")
    if kind == "release plan":
        st.caption("Only a draft or rejected plan can be deleted. Nothing was ever published by a plan.")
    ack = st.checkbox(f"I understand this {kind} will be deleted", key="del_simple_ack")
    reason = st.text_input("Reason (recorded in the audit log)", key="del_simple_reason")
    if st.button(f"Delete {kind} permanently", key="del_simple_confirm"):
        fn = o.deletion.delete_release_plan if kind == "release plan" else o.deletion.delete_milestone
        if run_action(lambda: fn(ident, actor, confirm=bool(ack), reason=reason), f"{kind.capitalize()} deleted (audited)"):
            _forget("rl_sel", "del_simple_ack", "del_simple_reason")
            st.rerun()


def release_plan_controls(o, plan, actor) -> None:
    if actor is not None and plan.status in ("draft", "rejected") and plan.approval_id is None:
        if st.button("Delete release plan…", key="del_rl_open"):
            _simple_dialog(o, "release plan", plan.id, f"{plan.version} [{plan.status}]")


def milestone_controls(o, milestones, actor) -> None:
    if actor is None or not milestones:
        return
    with st.expander("Delete a milestone"):
        by_id = {m.id: m for m in milestones}
        mid = st.selectbox("Milestone", sorted(by_id), key="del_ms_sel", format_func=lambda i: by_id[i].name)
        if st.button("Delete milestone…", key="del_ms_open"):
            _simple_dialog(o, "milestone", mid, by_id[mid].name)


# ------------------------------------------------------------------------------------------------------ workspace reset
@st.dialog("Reset workspace", width="large")
def _reset_dialog(o) -> None:
    actor = current_principal(o)
    try:
        inv = o.deletion.reset_inventory(actor)
    except StudioOSError as e:
        st.error(md_escape(e, 500))
        return
    st.error("This clears ALL project data in the workspace. A verified backup is made first; nothing is changed if it fails.")
    rows = [{"id": p["id"], "name": p["name"], "tasks": p["tasks"], "access": p["access"],
             "removed": ", ".join(f"{v} {k}" for k, v in p["will_remove"].items()) or "-",
             "kept hidden": ", ".join(f"{v} {k}" for k, v in p["will_retain"].items()) or "-"} for p in inv["projects"]]
    table(rows, "There are no projects to clear.")
    _counts("Preserved (unchanged)", inv["preserved"])
    st.caption(inv["note"])
    for b in inv["blockers"]:
        st.error(md_escape(b, 300))
    phrase = st.text_input(f"Type {inv['confirm_phrase']} to confirm", key="del_rs_phrase")
    reason = st.text_input("Reason (recorded in the audit log)", key="del_rs_reason")
    if st.button("Back up and reset workspace", key="del_rs_confirm", disabled=bool(inv["blockers"])):
        def go():
            st.session_state["_reset_result"] = o.deletion.reset_workspace(
                actor, confirm_phrase=phrase, expected_projects=inv["project_count"], reason=reason)
        if run_action(go, "Workspace reset (backed up, verified, audited)"):
            _forget("pj_sel", "tk_sel", "del_rs_phrase", "del_rs_reason")
            st.rerun()


def reset_controls(o, actor) -> None:
    """Studio owners only (the service enforces it too). Nobody else is shown the control."""
    if actor is None or "change_governance" not in o.identity.permissions_of(actor):
        return
    st.subheader("Reset workspace (owner only)")
    st.caption("Clears every project and its tasks from the workspace after a verified backup. Users, sign-in, settings, agents, "
               "the schema and the audit history are preserved. Nothing runs until you confirm in the next step.")
    res = st.session_state.get("_reset_result")
    if res:
        st.success(f"Last reset: {res['projects']} project(s) cleared. Backup {md_escape(res['backup_id'], 80)} verified; "
                   f"audit chain intact: {res['audit_chain_ok']}.")
    if st.button("Reset workspace…", key="del_rs_open"):
        _reset_dialog(o)
