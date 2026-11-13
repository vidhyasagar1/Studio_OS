import streamlit as st

from ...core.models import ActionCategory, ApprovalStatus
from ...governance.approval_manager import SCOPED_CATEGORIES
from ...governance.policy_manager import POLICY_TABLE
from ..components.ui import page_header, current_principal, select_obj, badge, md_escape, need_actor, plain, run_action, table, visible_projects


def render(o) -> None:
    page_header("Approval Center")
    st.caption("Only a signed-in, authorized human can decide or revoke. Agents, system identities and typed names "
               "are refused. Approvals are single-use, category-specific, scoped (spend) and expire.")
    actor = need_actor(o)
    pending = o.insights.pending_approvals(current_principal(o))
    st.subheader(f"Pending ({len(pending)})")
    if not pending:
        st.caption("No pending approvals.")
    for ap in pending:
        with st.container(border=True):
            st.markdown(f"**#{ap.id} {ap.category.value}** - {md_escape(ap.subject)}")
            badge(ap.status.value)
            st.caption(md_escape(f"risk: {ap.risk.value} | needs: {ap.required_permission}"
                                 + (f" | evidence: {'; '.join(ap.evidence)}" if ap.evidence else ""), 500))
            scope = (f" | project {ap.project_id}, up to {ap.max_amount} {ap.currency}" if ap.max_amount else "")
            st.caption(md_escape(f"requested by {ap.requested_by} at {ap.created_at}; expires {ap.expires_at}{scope}", 400))
            if ap.details:
                plain(ap.details)
            note = st.text_input("Decision note", key=f"ap_note_{ap.id}")
            c1, c2 = st.columns(2)
            if c1.button("Approve", key=f"ap_ok_{ap.id}") and actor:
                if run_action(lambda ap=ap: o.approvals.decide(ap.id, True, actor, note), "Approved"):
                    st.rerun()
            if c2.button("Reject", key=f"ap_no_{ap.id}") and actor:
                if run_action(lambda ap=ap: o.approvals.decide(ap.id, False, actor, note), "Rejected"):
                    st.rerun()
    with st.expander("Request an approval"):
        with st.form("ap_new"):
            cat = st.selectbox("Category", [c.value for c in ActionCategory], key="ap_cat",
                               format_func=lambda v: f"{v} - {POLICY_TABLE[ActionCategory(v)]}")
            subject = st.text_input("Subject", key="ap_subject")
            details = st.text_area("Details", key="ap_details")
            projects = visible_projects(o)
            proj = select_obj("Project (spend approvals)", [None] + projects, key="ap_proj",
                                format_func=lambda p: "-" if p is None else f"#{p.id} {p.name}"[:80])
            evidence = st.text_area("Evidence references (one per line)", key="ap_evidence")
            amount = st.number_input("Maximum amount (spend / budget-change approvals)", min_value=0.0, step=1.0, key="ap_amount")
            currency = st.selectbox("Currency", ["USD", "EUR", "GBP", "CAD", "AUD", "JPY", "CHF", "SEK"], key="ap_cur")
            if st.form_submit_button("Request") and actor:
                spend = ActionCategory(cat) in SCOPED_CATEGORIES
                if run_action(lambda: o.approvals.request(
                        ActionCategory(cat), subject, actor, details=details,
                        evidence=[ln.strip() for ln in evidence.splitlines() if ln.strip()],
                        project_id=proj.id if spend and proj else None,
                        max_amount=amount if spend else None, currency=currency if spend else None),
                        "Approval requested"):
                    st.rerun()
    st.subheader("History")
    flt = st.selectbox("Filter", ["all"] + [s.value for s in ApprovalStatus], key="ap_filter")
    rows = o.insights.approvals(current_principal(o), None if flt == "all" else ApprovalStatus(flt))
    table([{"id": a.id, "category": a.category.value, "subject": a.subject, "status": a.status.value,
            "requested_by": a.requested_by, "decided_by": a.decided_by, "used": a.consumed,
            "revoked": a.revoked, "expires": a.expires_at} for a in rows], "No approvals recorded.")
    approved = [a for a in rows if a.status == ApprovalStatus.APPROVED and not a.revoked]
    if actor and approved:
        with st.expander("Revoke an approval"):
            sel = select_obj("Approval", approved, key="ap_rev_sel", format_func=lambda a: f"#{a.id} {a.subject}"[:90])
            reason = st.text_input("Reason", key="ap_rev_reason")
            if st.button("Revoke", key="ap_rev"):
                if run_action(lambda: o.approvals.revoke(sel.id, actor, reason), "Revoked"):
                    st.rerun()
    st.subheader("Audit trail")
    table([{"at": e.at, "actor": e.actor, "verified": e.actor_verified, "action": e.action, "approval": e.entity_id}
           for e in o.insights.audit_events(current_principal(o), limit=30, category="approval")], "No approval audit entries.")
