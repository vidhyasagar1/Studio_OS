"""Budget reservations and category limits. Amounts are typed as TEXT and passed unchanged to the service, which converts them exactly
to integer minor units (the number of decimals follows the currency: JPY 0, USD 2, KWD 3) and refuses anything it cannot represent.
Reserving needs record_expenditure, a scoped single-use approval and a unique reference; limits need approve_budget."""
from __future__ import annotations

import streamlit as st

from ...core.models import BudgetCategory
from ..components.ui import reads, select_obj, md_escape, run_action, table


def render(o, project, actor, currency: str) -> None:
    st.subheader("Category limits, reservations and per-category position")
    rep = reads(o).budget_report(project.id)
    table([{"category": c, "limit": v["limit"] if v["limit"] is not None else "(none)", "planned": v["planned"],
            "reserved": v["reserved"], "actual": v["actual"]} for c, v in rep["categories"].items()],
          "No category has a limit, plan, reservation or spend yet.")
    reservations = reads(o).budget_reservations(project.id)
    table([{"id": r.id, "category": r.category.value, "amount": r.amount, "currency": r.currency, "status": r.status,
            "reference": r.reference, "approval": r.approval_id, "by": r.reserved_by} for r in reservations],
          "No reservations yet. A reservation is an approved commitment that holds funds.")
    if not actor:
        return
    cats = [c.value for c in BudgetCategory]
    a, b = st.columns(2)
    with a.form("bc_limit"):
        st.markdown(f"**Set a category limit** ({md_escape(currency)}; needs approve_budget)")
        cat = st.selectbox("Category", cats, key="bc_lcat")
        amount = st.text_input("Limit", key="bc_lamount", help="Exact amount; decimals follow the currency")
        note = st.text_input("Note", key="bc_lnote")
        if st.form_submit_button("Set limit"):
            if run_action(lambda: o.budget.set_category_limit(project.id, BudgetCategory(cat), amount, actor, note), "Limit set"):
                st.rerun()
    with b.form("bc_reserve"):
        st.markdown("**Reserve funds** (needs record_expenditure and an approved, scoped approval)")
        rcat = st.selectbox("Category", cats, key="bc_rcat")
        ramount = st.text_input("Amount", key="bc_ramount")
        ref = st.text_input("Reference (unique, e.g. a purchase order)", key="bc_rref")
        aid = st.number_input("Approval id", min_value=0, step=1, key="bc_raid")
        if st.form_submit_button("Reserve"):
            if run_action(lambda: o.budget.reserve(project.id, ramount, currency, BudgetCategory(rcat), ref, int(aid) or None, actor),
                          "Reserved"):
                st.rerun()
    active = [r for r in reservations if r.status == "active"]
    if active:
        with st.form("bc_release"):
            st.markdown("**Release a reservation** (frees the funds; the approval stays used)")
            res = select_obj("Reservation", active, key="bc_rel_sel", format_func=lambda r: f"#{r.id} {r.category.value} {r.amount} {r.currency}")
            why = st.text_input("Reason (required)", key="bc_rel_why")
            if st.form_submit_button("Release"):
                if run_action(lambda: o.budget.release_reservation(res.id, actor, why), "Released"):
                    st.rerun()
