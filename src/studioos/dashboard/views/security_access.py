"""Security and Access: project access overview, security events, failed logins, operator administration.

The page only decides what to show; every read and every action is authorized by the backend (`o.security`, `o.identity`).
Destructive actions need an explicit confirmation box. The browser never supplies a role or identity: the signed principal is
read from the verified session and re-verified on each call."""
import json

import streamlit as st

from ...core.exceptions import StudioOSError
from ...core.identity import ROLES, Permission
from ..components.ui import reads, page_header, badge, current_principal, md_escape, plain, run_action, table


def render(o) -> None:
    page_header("Security and Access")
    principal = current_principal(o)
    if principal is None:
        st.info("Sign in (sidebar) to see project access and security information.")
        return
    admin = Permission.MANAGE_OPERATORS.value in o.identity.permissions_of(principal)
    tabs = st.tabs(["Project access", "Security events", "Operators and sessions"])
    with tabs[0]:
        _project_access(o, principal, admin)
    with tabs[1]:
        _events(o, principal) if admin else st.info("Security events are visible to studio owners (manage_operators).")
    with tabs[2]:
        _operators(o, principal) if admin else st.info("Operator administration needs the manage_operators permission.")


def _project_access(o, principal, admin: bool) -> None:
    rows = o.security.project_access(principal)
    if not rows:
        st.caption("No projects are visible to you.")
        return
    table([{"project": md_escape(r["name"], 60), "mode": r["access_mode"], "members": r["members"],
            "roles": ", ".join(f"{k}:{v}" for k, v in sorted(r["roles"].items())), "owners": ", ".join(r["owners"]),
            "your role": r["my_role"] or "-", "note": r["warning"]} for r in rows])
    st.caption("Change membership, roles and the access mode on the Projects page (project owners and admins).")
    # only studio owners and project owners may transition a project, so nobody else is shown the control
    _transition(o, principal, [r for r in rows if r["access_mode"] == "open" and (admin or r["my_role"] == "owner")])
    chosen = st.selectbox("Membership history of", [r["project_id"] for r in rows], key="sa_hist",
                          format_func=lambda i: md_escape(next(r["name"] for r in rows if r["project_id"] == i), 60))
    table([{"at": h["at"], "operator": md_escape(h["operator"], 60), "change": h["action"], "from": h["role_from"] or "",
            "to": h["role_to"] or "", "by": md_escape(h["actor"], 60)} for h in reads(o).membership_history(chosen)][-100:],
          "No membership changes recorded.")


def _transition(o, principal, open_rows) -> None:
    """Controlled open -> members transition: inventory, impact and recommendations first, then an explicit confirmation."""
    if not open_rows:
        return
    with st.expander(f"Legacy open projects ({len(open_rows)}): move to members-only"):
        chosen = st.selectbox("Open project", [r["project_id"] for r in open_rows], key="sa_tr_proj",
                              format_func=lambda i: md_escape(next(r["name"] for r in open_rows if r["project_id"] == i), 60))
        rep = reads(o).transition_report(chosen)
        inv = rep["inventory"]
        st.caption(f"Inventory: {inv['tasks']} tasks ({inv['open_tasks']} open), {inv['memory_entries']} memory entries, "
                   f"{inv['workflow_runs']} workflow runs, {inv['audit_events']} audit events. All of it is preserved; only who may "
                   f"act changes. Agents with work here: {md_escape(', '.join(rep['agents_with_open_tasks']) or 'none', 200)}.")
        table([{"operator": md_escape(r["operator"], 60), "global role": r["global_role"], "recorded actions here": r["activity_events"],
                "recommended project role": r["recommended_role"], "why": md_escape(r["reason"], 120)}
               for r in rep["recommendations"]], "No operators.")
        names = [r["operator"] for r in rep["recommendations"] if r["already_member"] is None]
        default = [r["operator"] for r in rep["recommendations"] if r["activity_events"] and r["already_member"] is None]
        keep = st.multiselect("Operators who keep access (with their recommended role)", names, default=default, key="sa_tr_keep")
        lose = [n for n in rep["would_lose_access"] if n not in keep and n.lower() != principal.id.lower()]
        st.markdown(f"Operators who will **lose access**: {md_escape(', '.join(lose) or 'none', 300)}  (you become the project owner)")
        sure = st.checkbox("I understand that everyone else loses access", key="sa_tr_ok")
        plan = {r["operator"]: r["recommended_role"] for r in rep["recommendations"] if r["operator"] in keep}
        if st.button("Switch to members-only", key="sa_tr_go", disabled=not sure):
            if run_action(lambda: o.access.transition_to_members(chosen, principal, plan, confirm=True), "Project is now members-only"):
                st.rerun()


def _events(o, principal) -> None:
    fails = o.security.login_failures(principal, 24)
    c = st.columns(3)
    c[0].metric("Failed sign-ins (24h)", fails["failed"])
    c[1].metric("Lockouts (24h)", fails["locked_out"])
    c[2].metric("Operators with failures", len(fails["by_operator"]))
    only_denied = st.checkbox("Only denials", value=True, key="sa_denied")
    limit = st.slider("Events", 10, 500, 100, key="sa_limit")
    table([{**e, "actor": md_escape(e["actor"], 60), "reason": md_escape(e["reason"], 160)}
           for e in o.security.security_events(principal, limit, only_denied)], "No matching security events.")
    _integrity(o, principal)


def _integrity(o, principal) -> None:
    """Audit integrity: chain + checkpoints + historical boundary, on-demand verification, checkpoints and exportable anchors."""
    r = o.audit.verify_integrity()
    (st.success if r["ok"] else st.error)(
        f"Audit chain: {'verified' if r['ok'] else 'BROKEN at row ' + str(r['first_break']) + ': ' + md_escape(r['reason'], 160)} "
        f"({r['hashed']} hashed rows, {r['legacy_unchained']} legacy, {r['checkpoints']['count']} checkpoints)")
    b = r["boundary"]
    if b and b["legacy_count"]:
        st.caption(f"Historical boundary: the first {b['legacy_count']} events (ids up to {b['legacy_last_id']}) predate the hash chain; "
                   "they are preserved unchanged and cannot be verified.")
    if r["truncation_detected"]:
        st.error("A checkpoint names events beyond the end of the log: the newest records were truncated.")
    st.caption(md_escape(r["limits"], 200))
    with st.expander("Audit checkpoints and anchors"):
        sure = st.checkbox("I confirm", key="sa_cp_ok")
        c = st.columns(3)
        if c[0].button("Verify now", key="sa_verify"):
            try:
                st.session_state["sa_verify_result"] = o.audit.verify_integrity_as(principal)["ok"]
            except StudioOSError as e:
                st.error(md_escape(e, 300))
        if "sa_verify_result" in st.session_state:
            st.caption("Last on-demand verification: " + ("OK" if st.session_state["sa_verify_result"] else "FAILED"))
        if c[1].button("Create checkpoint", key="sa_cp_go", disabled=not sure):
            if run_action(lambda: o.audit.create_checkpoint(principal), "Checkpoint created"):
                st.rerun()
        if c[2].button("Export anchor", key="sa_anchor_go", disabled=not sure):
            try:
                st.session_state["sa_anchor"] = json.dumps(o.audit.export_anchor(principal), indent=1)
            except StudioOSError as e:
                st.error(md_escape(e, 300))
        if "sa_anchor" in st.session_state:
            st.download_button("Download anchor (JSON) - keep it OUTSIDE this machine", st.session_state["sa_anchor"],
                               file_name="studioos_audit_anchor.json", mime="application/json", key="sa_anchor_dl")
        text = st.text_area("Verify the database against a saved anchor (paste its JSON)", key="sa_anchor_text")
        if st.button("Verify anchor", key="sa_anchor_verify", disabled=not text.strip()):
            res = o.audit.verify_against_anchor(text)
            (st.success if res["ok"] else st.error)("Anchor verified." if res["ok"] else md_escape(res["reason"], 300))


def _operators(o, principal) -> None:
    ops = o.security.operators(principal)
    table([{**r, "name": md_escape(r["name"], 60)} for r in ops])
    names = [r["name"] for r in ops]
    who = st.selectbox("Operator", names, key="sa_op") if names else None
    if who:
        info = o.identity.describe_operator(who, principal)
        st.markdown(f"**{md_escape(info['name'])}** - role `{info['role']}` - {'active' if info['active'] else 'DISABLED'}")
        plain(", ".join(info["permissions"]) or "no operator permissions")
        table([{"project": p["project_id"], "project role": p["role"]} for p in info["projects"]], "Not a member of any project.")
        _actions(o, principal, info)
    with st.expander("Create operator"):
        with st.form("sa_create"):
            name = st.text_input("Name", key="sa_new_name")
            role = st.selectbox("Global role", ROLES, index=ROLES.index("viewer"), key="sa_new_role")
            secret = st.text_input("Initial passphrase (min 12 characters)", type="password", key="sa_new_secret")
            if st.form_submit_button("Create operator"):
                if run_action(lambda: o.identity.create_operator(name, role, secret, principal), "Operator created"):
                    st.rerun()


def _actions(o, principal, info) -> None:
    name = info["name"]
    c = st.columns(2)
    with c[0]:
        role = st.selectbox("New global role", ROLES, index=ROLES.index(info["role"]), key="sa_role")
        sure = st.checkbox("I confirm this role change", key="sa_role_ok")
        if st.button("Change role", key="sa_role_go", disabled=not sure or role == info["role"]):
            if run_action(lambda: o.identity.set_role(name, role, principal), "Role changed (their sessions end)"):
                st.rerun()
    with c[1]:
        reason = st.text_input("Reason (required to end sessions or disable)", key="sa_reason")
        sure2 = st.checkbox("I confirm this action", key="sa_dis_ok")
        if info["active"]:
            if st.button("End all sessions", key="sa_kill", disabled=not (sure2 and reason.strip())):
                if run_action(lambda: o.identity.revoke_operator_sessions(name, principal, reason), "Sessions ended"):
                    st.rerun()
            if st.button("Disable operator", key="sa_disable", disabled=not sure2):
                if run_action(lambda: o.identity.deactivate_operator(name, principal), "Operator disabled"):
                    st.rerun()
        elif st.button("Re-enable operator", key="sa_enable", disabled=not sure2):
            if run_action(lambda: o.identity.reactivate_operator(name, principal), "Operator re-enabled"):
                st.rerun()
