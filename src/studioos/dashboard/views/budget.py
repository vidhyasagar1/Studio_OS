import streamlit as st

from ...core.models import ALLOWED_CURRENCIES, BudgetCategory
from ..components.ui import reads, current_principal, page_header, need_actor, project_picker, run_action, table
from . import _budget_controls


def render(o) -> None:
    page_header("Budget Management")
    st.caption("Every actual expenditure needs: an approved budget with headroom, a matching single-use approval "
               "(project + maximum amount + currency), a unique reference, and an authorized signed-in recorder. "
               "There is no override. Rejected attempts are recorded.")
    project = project_picker(o, "bg_proj")
    if project is None:
        return
    s = reads(o).budget_summary(project.id)
    c = st.columns(6)
    cur = s.currency or o.settings.default_currency
    c[0].metric("Approved", "not set" if s.approved is None else f"{s.approved:,.2f} {cur}")
    c[1].metric("Allocated to categories", f"{s.allocated:,.2f}")
    c[2].metric("Planned (proposed)", f"{s.planned:,.2f}")
    c[3].metric("Committed (reserved)", f"{s.reserved:,.2f}")
    c[4].metric("Actual", f"{s.actual:,.2f}")
    c[5].metric("Remaining", "-" if s.remaining is None else f"{s.remaining:,.2f}")
    st.caption("Planned = a proposal. Committed = approved and reserved. Actual = spent, with reference and approval.")
    pend = [a for a in o.insights.pending_approvals(current_principal(o)) if a.project_id == project.id
            and a.category.value in ("purchase", "paid_subscription", "budget_change")]
    if pend:
        st.write(f"**Pending expenditure approvals:** {len(pend)} (decide them in the Approval Center)")
    if s.over_budget:
        st.error("Actual spend exceeds the approved budget.")
    if s.planned_exceeds_approved:
        st.warning("Planned spend exceeds the approved budget.")
    if s.by_category:
        st.bar_chart(s.by_category)
    actor = need_actor(o)
    if actor:
        a, b = st.columns(2)
        with a.form("bg_approve"):
            st.markdown("**Approve budget** (needs approve_budget)")
            amount = st.number_input("Approved budget", min_value=0.0, step=50.0, key="bg_amount")
            ccy = st.selectbox("Currency", sorted(ALLOWED_CURRENCIES), index=sorted(ALLOWED_CURRENCIES).index(cur), key="bg_ccy")
            if st.form_submit_button("Set approved budget"):
                if run_action(lambda: o.budget.set_approved_budget(project.id, amount, actor, ccy), "Budget approved"):
                    st.rerun()
        with b.form("bg_plan"):
            st.markdown("**Planned expenditure** (a plan, not spending)")
            pa = st.number_input("Planned amount", min_value=0.0, step=10.0, key="bg_pamount")
            pc = st.selectbox("Category", [c.value for c in BudgetCategory], key="bg_pcat")
            pd = st.text_input("Description", key="bg_pdesc")
            if st.form_submit_button("Add planned expenditure"):
                if run_action(lambda: o.budget.add_planned(project.id, pa, BudgetCategory(pc), pd, actor=actor), "Planned"):
                    st.rerun()
        with st.form("bg_actual"):
            st.markdown("**Record actual expenditure** (needs record_expenditure and an approval)")
            aa = st.number_input("Amount", min_value=0.0, step=10.0, key="bg_aamount")
            acur = st.selectbox("Currency", sorted(ALLOWED_CURRENCIES), index=sorted(ALLOWED_CURRENCIES).index(cur), key="bg_acur")
            ac = st.selectbox("Expense category", [c.value for c in BudgetCategory], key="bg_acat")
            ref = st.text_input("Reference (invoice / receipt id)", key="bg_aref")
            aid = st.number_input("Approval id", min_value=0, step=1, key="bg_aid")
            ad = st.text_input("Description", key="bg_adesc")
            if st.form_submit_button("Record actual"):
                if run_action(lambda: o.budget.add_actual(project.id, aa, acur, BudgetCategory(ac), ref,
                                                          int(aid) or None, actor, description=ad), "Recorded"):
                    st.rerun()
        with st.expander("Record non-financial usage (time, quotas) - never money"):
            with st.form("bg_usage"):
                kind = st.text_input("Kind", key="bg_ukind")
                qty = st.number_input("Quantity", min_value=0.0, key="bg_uqty")
                unit = st.text_input("Unit", key="bg_uunit")
                if st.form_submit_button("Record usage"):
                    if run_action(lambda: o.budget.add_usage_record(project.id, kind, qty, unit, actor=actor), "Recorded"):
                        st.rerun()
    _budget_controls.render(o, project, actor, cur)
    st.subheader("Ledger (append-only)")
    table([{"id": e.id, "kind": e.kind.value, "category": e.category.value, "amount": e.amount,
            "currency": e.currency, "reference": e.reference, "approval": e.approval_id,
            "recorded_by": e.recorded_by, "description": e.description} for e in reads(o).budget_entries(project.id)],
          "No budget entries yet.")
    st.subheader("Approved-budget history")
    table(reads(o).budget_allocations(project.id), "No allocations yet.")
    st.subheader("Rejected expenditure attempts")
    table(reads(o).budget_rejections(project.id), "None recorded.")
    st.subheader("Usage records (non-financial)")
    table(reads(o).budget_usage_records(project.id), "None recorded.")
