"""Governance Overview: pending approvals, approval history, policy decisions, budget usage and reservations (read-only).
Data comes from `o.security.governance`, which limits everything to the projects the signed-in operator may view."""
import streamlit as st

from ..components.ui import page_header, current_principal, md_escape, table


def render(o) -> None:
    page_header("Governance Overview")
    st.caption("Read-only summary. Decide approvals on 'Governance and Approvals'; manage budgets on 'Budget and Finance'.")
    principal = current_principal(o)
    if principal is None:
        st.info("Sign in (sidebar) to see governance information for your projects.")
        return
    data = o.security.governance(principal)
    c = st.columns(3)
    c[0].metric("Pending approvals", len(data["pending"]))
    c[1].metric("Recent decisions", len(data["history"]))
    c[2].metric("Policy decisions shown", len(data["policy_decisions"]))
    tabs = st.tabs(["Pending approvals", "Approval history", "Policy decisions", "Budget and reservations"])
    with tabs[0]:
        table([{**a, "subject": md_escape(a["subject"], 120), "requested_by": md_escape(a["requested_by"], 60)}
               for a in data["pending"]], "No pending approvals.")
    with tabs[1]:
        table([{**a, "decided_by": md_escape(a["decided_by"] or "", 60), "requested_by": md_escape(a["requested_by"], 60)}
               for a in data["history"]], "No decided approvals yet.")
    with tabs[2]:
        table([{**e, "actor": md_escape(e["actor"], 60), "reason": md_escape(e["reason"], 160)}
               for e in data["policy_decisions"]], "No policy decisions recorded for your projects.")
    with tabs[3]:
        for b in data["budget"]:
            st.markdown(f"**{md_escape(b['name'], 80)}** - approved {b['approved']}, available {b['available']}, "
                        f"actual {b['actual']}")
            table(b["reservations"], "No reservations.")
        if not data["budget"]:
            st.caption("No projects are visible to you.")
