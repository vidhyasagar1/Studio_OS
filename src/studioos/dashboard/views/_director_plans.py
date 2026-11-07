"""Studio Director plans: propose (rule-based or AI-assisted from a LOCAL provider), review, approve/reject, create the run, and the
parallel-batch analysis. The page only collects input and shows results; every action is authorized by the backend
(`director.plan`, `director.decide_plan`, `director.instantiate`). All stored text (objective, rationale) is untrusted and is shown
escaped or as plain text."""
from __future__ import annotations

import streamlit as st

from ...core.exceptions import StudioOSError, ValidationFailed
from ...core.models import ProviderStatus
from ...studio.director import StructuredObjective
from ..components.ui import select_obj, current_principal, md_escape, plain, run_action, table


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]


def render(o, project, actor) -> None:
    principal = current_principal(o)
    st.caption("A plan is stored as a DRAFT. Nothing is created until a person with approval rights approves it and an operator creates "
               "the run. AI-assisted plans use a local model only, may only choose among the registered workflows, and are proposals.")
    if actor:
        _form(o, project, actor)
    try:
        plans = o.director.plans(project.id, principal)
    except StudioOSError as e:
        st.info(md_escape(e, 300))
        return
    st.subheader(f"Stored plans ({len(plans)})")
    table([{"id": p["id"], "status": p["status"], "planner": p["planning_mode"], "workflow": p["plan"]["workflow_id"],
            "tasks": p["plan"]["tasks"], "blockers": len(p["plan"]["blockers"]), "created by": p["created_by"],
            "decided by": p["decided_by"] or "", "run": p["run_id"] or ""} for p in plans], "No plans stored for this project.")
    if plans:
        _detail(o, principal, actor, plans)
    _parallel(o, project, principal)


def _form(o, project, actor) -> None:
    local = [p["name"] for p in o.providers.list() if p["status"] == ProviderStatus.AVAILABLE.value
             and not getattr(o.providers.get(p["name"]), "external", False)
             and p["name"] not in ("deterministic", "claude_assisted")]
    with st.form("dp_form"):
        st.markdown("**New plan from a structured objective**")
        title = st.text_input("Title (3-120 characters)", key="dp_title")
        desc = st.text_area("Description", key="dp_desc", max_chars=2000)
        crit = st.text_area("Success criteria (one per line)", key="dp_crit")
        cons = st.text_area("Constraints (one per line)", key="dp_cons")
        c = st.columns(3)
        prio = c[0].selectbox("Priority", ["low", "normal", "high", "critical"], index=1, key="dp_prio")
        wf = c[1].selectbox("Workflow", ["(let the planner choose)"] + [w.id for w in o.workflow_registry.list()], key="dp_wf")
        assets = c[2].checkbox("Assets in scope", value=True, key="dp_assets")
        planner = st.radio("Planner", ["rule_based", "ai_assisted"], horizontal=True, key="dp_planner")
        provider = st.selectbox("Local provider (AI-assisted only)", local or ["(none available)"], key="dp_provider")
        if planner == "ai_assisted" and not local:
            st.info("No local AI provider is available: set STUDIOOS_LOCAL_MODEL_ENDPOINT (see AI_PROVIDER_SETUP.md).")
        if st.form_submit_button("Store as a draft plan"):
            try:
                obj = StructuredObjective(title=title, description=desc, success_criteria=_lines(crit), constraints=_lines(cons),
                                          priority=prio, workflow_id=None if wf.startswith("(") else wf,
                                          parameters={"assets_in_scope": bool(assets)})
            except Exception as e:                                    # pydantic ValidationError: show it, never crash
                st.error(md_escape(e, 400))
                return
            if run_action(lambda: o.director.propose_plan(project.id, obj, actor, planner=planner,
                                                          provider=None if provider.startswith("(") else provider),
                          "Draft plan stored. Review it below."):
                st.rerun()


def _detail(o, principal, actor, plans) -> None:
    sel = select_obj("Plan", plans, key="dp_sel", format_func=lambda p: f"#{p['id']} [{p['status']}] {p['plan']['workflow_id']}")
    try:
        full = o.director.get_plan(sel["id"], principal)
    except StudioOSError as e:
        st.error(md_escape(e, 300))
        return
    plan, obj = full["plan"], full["objective"]
    st.markdown(f"**{md_escape(obj['title'])}** · priority {md_escape(obj['priority'])} · planner: {md_escape(full['planner'], 160)}")
    if obj["description"]:
        plain(obj["description"])
    for label, key in (("Success criteria", "success_criteria"), ("Constraints", "constraints")):
        if obj[key]:
            st.markdown(f"**{label}:** " + "; ".join(md_escape(x, 200) for x in obj[key]))
    st.markdown("**Why this workflow:** " + "; ".join(md_escape(x, 300) for x in plan["chosen_because"]))
    if plan["blockers"]:
        st.warning("Blockers: " + "; ".join(md_escape(b, 200) for b in plan["blockers"]))
    if plan["approvals_required"]:
        st.info("Gated stages: " + "; ".join(md_escape(a, 200) for a in plan["approvals_required"]))
    st.write("Order of work (stages in the same line are independent): " +
             " -> ".join("[" + ", ".join(md_escape(s) for s in layer) + "]" for layer in plan["layers"]))
    st.caption(f"Rough sizing {plan['estimated_hours']:g} h (placeholder {4} h per stage, not a forecast).")
    if full["decided_by"]:
        st.caption(f"Decided by {md_escape(full['decided_by'])}: {md_escape(full['decision_note'] or '(no note)', 300)}")
    if not actor:
        return
    if full["status"] == "draft":
        note = st.text_input("Decision note", key="dp_note")
        c = st.columns(2)
        if c[0].button("Approve this plan (needs approval rights)", key="dp_approve"):
            if run_action(lambda: o.director.decide_plan(full["id"], True, actor, note), "Plan approved"):
                st.rerun()
        if c[1].button("Reject this plan", key="dp_reject"):
            if run_action(lambda: o.director.decide_plan(full["id"], False, actor, note), "Plan rejected"):
                st.rerun()
    elif full["status"] == "approved":
        mode = st.selectbox("Run mode", ["planning_only", "manual_execution"], key="dp_mode")
        if st.button("Create the workflow run from this approved plan", key="dp_instantiate"):
            if run_action(lambda: o.director.instantiate_plan(full["id"], actor, mode), "Run created from the plan"):
                st.rerun()


def _parallel(o, project, principal) -> None:
    with st.expander("Which ready tasks could safely run side by side? (analysis only; nothing is started)"):
        n = st.number_input("Maximum batch size", min_value=1, max_value=5, value=3, step=1, key="dp_batch")
        if st.button("Analyse", key="dp_analyse"):
            try:
                res = o.director.parallel_batch(project.id, principal, int(n))
            except (StudioOSError, ValidationFailed) as e:
                st.error(md_escape(e, 300))
                return
            table(res["batch"], "No task is ready to run.")
            if res["excluded"]:
                st.caption("Not in the batch:")
                table([{"task": x["task_id"], "title": x["title"], "reason": x["reason"]} for x in res["excluded"]])
            st.caption(res["note"])
