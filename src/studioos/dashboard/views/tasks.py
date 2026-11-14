import streamlit as st

from ...core.models import ActionCategory, TaskPriority, TaskStatus
from . import _deletion
from ..components.ui import (reads, select_id, page_header, select_obj, badge, current_principal, demo_notice, lines, md_escape, need_actor, plain, project_picker,
                             run_action, table, visible_projects)


# Every task status belongs to exactly one metric group, so the tiles always add up to "Tasks shown".
METRIC_GROUPS = (("Draft", ("draft",)), ("Queued", ("pending", "ready", "assigned")),
                 ("Active", ("in_progress", "review", "revision_required")), ("Done", ("completed", "cancelled")),
                 ("Needs attention", ("blocked", "failed")))
BOARD_CARDS_PER_COLUMN = 30


def _board(board: dict) -> None:
    """Kanban: fixed-width columns inside a horizontally scrolling container (see the static CSS), one bordered card per task.
    All task text is untrusted and goes through md_escape."""
    with st.container(key="kanban"):
        cols = st.columns(len(board))
        for col, (status_name, items) in zip(cols, board.items()):
            with col:
                st.markdown(f"**{status_name.replace('_', ' ').title()}**  \n{len(items)} task{'' if len(items) == 1 else 's'}")
                if not items:
                    st.caption("No tasks in this column.")
                for t in items[:BOARD_CARDS_PER_COLUMN]:
                    with st.container(border=True):
                        st.markdown(f"**#{t.id}** {md_escape(t.title, 90)}")
                        st.caption(md_escape(f"{t.priority.value} priority - " + (t.assignee_agent_id or "unassigned")
                                             + (f" - due {t.due_date}" if t.due_date else ""), 120))
                if len(items) > BOARD_CARDS_PER_COLUMN:
                    st.caption(f"+{len(items) - BOARD_CARDS_PER_COLUMN} more (use the filters or the List view)")


def render(o) -> None:
    page_header("Task Management")
    project = project_picker(o, "tk_proj", allow_all=True)
    if o.tasks.list_projects() == []:
        return
    if project is None:
        demo_notice(o)
    c = st.columns(4)
    status = c[0].selectbox("Status", ["any"] + [s.value for s in TaskStatus], key="tk_status")
    prio = c[1].selectbox("Priority", ["any"] + [p.value for p in TaskPriority], key="tk_prio")
    agents = [a.id for a in o.agents.list()]
    who = c[2].selectbox("Agent", ["any"] + agents, key="tk_agent")
    text = c[3].text_input("Search", key="tk_text")
    tasks = o.tasks.list_tasks(
        project_id=project.id if project else None,
        status=None if status == "any" else TaskStatus(status),
        priority=None if prio == "any" else TaskPriority(prio),
        assignee=None if who == "any" else who, text=text or None, principal=current_principal(o))
    shown = {p.id for p in visible_projects(o)}                  # signed-out visitors have no principal to enforce
    tasks = [t for t in tasks if t.project_id in shown]
    demo_ids = {p.id for p in o.tasks.list_projects() if p.is_demo}
    waiting = {w["task_id"] for w in o.tasks.waiting_approval(project.id if project else None, principal=current_principal(o))}
    rows = []
    for t in tasks:
        why = o.tasks.readiness(t.id, current_principal(o))["reasons"]
        rows.append({"id": t.id, "project": t.project_id, "demo": t.project_id in demo_ids, "title": t.title,
                     "status": t.status.value, "priority": t.priority.value, "agent": t.assignee_agent_id,
                     "due": t.due_date, "deps": len(o.tasks.deps.direct(t.id)),
                     "blockers": "; ".join(why) if t.status.value not in ("completed", "cancelled") else "",
                     "approval": ("waiting for " + t.approval_category.value) if t.id in waiting else
                                 (t.approval_category.value + " (granted)" if t.approval_category and t.gate_approval_id
                                  else (t.approval_category.value if t.approval_category else ""))})
    counts: dict[str, int] = {}
    for t in tasks:
        counts[t.status.value] = counts.get(t.status.value, 0) + 1
    m = st.columns(len(METRIC_GROUPS) + 1)
    m[0].metric("Tasks shown", len(tasks))
    for col, (label, members) in zip(m[1:], METRIC_GROUPS):
        col.metric(label, sum(counts.get(s, 0) for s in members), help="Statuses: " + ", ".join(members))
    view = st.radio("View", ["List", "Board"], horizontal=True, key="tk_view")
    if view == "List":
        table(rows, "No tasks match.")
    else:
        _board(o.insights.board_from(tasks))                      # the SAME filtered list as the table and the metrics

    actor = None
    with st.expander("Create task"):
        actor = need_actor(o)
        pid = project.id if project else None
        with st.form("new_task"):
            if project is None:                       # "All projects" view: choose the target project here
                choices = {p.id: p for p in visible_projects(o) if not p.is_demo}
                if choices:
                    pid = st.selectbox("Project", list(choices), key="nt_project",
                                       format_func=lambda i: f"#{i} {choices[i].name}"[:120])
                else:
                    st.caption("No real (non-demo) project available: create one on the Projects page first.")
            title = st.text_input("Title", key="nt_title")
            desc = st.text_area("Description", key="nt_desc")
            cc = st.columns(3)
            nprio = cc[0].selectbox("Priority", [p.value for p in TaskPriority], index=1, key="nt_prio")
            due = cc[1].text_input("Due date (YYYY-MM-DD)", key="nt_due")
            gate = cc[2].selectbox("Requires approval for", ["(none)"] + [c.value for c in ActionCategory], key="nt_gate")
            crit = st.text_area("Acceptance criteria (one per line)", key="nt_crit")
            deliv = st.text_area("Deliverables (one per line)", key="nt_deliv")
            agent = st.selectbox("Assign to", ["(unassigned)"] + agents, key="nt_agent")
            submitted = st.form_submit_button("Create task")
            if submitted and not (actor and pid):
                st.warning("Sign in as an operator and pick a specific project above to create a task.")
            if submitted and actor and pid:
                if run_action(lambda: o.tasks.create_task(
                        pid, title, desc, TaskPriority(nprio), lines(crit), lines(deliv), due or None,
                        None if gate == "(none)" else ActionCategory(gate),
                        None if agent == "(unassigned)" else agent, actor), "Task created"):
                    st.rerun()
    if not tasks:
        return

    st.subheader("Task detail")
    # Options are ids, not Task objects: a changed Task (e.g. after Submit) is no longer equal to the old option, which made
    # Streamlit reset the selection to the first task and the action buttons seemed to vanish.
    by_id = {x.id: x for x in tasks}
    sel_id = select_id("Task", sorted(by_id), key="tk_sel", format_func=lambda i: f"#{i} [{by_id[i].status.value}] {by_id[i].title}")
    t = o.tasks.get_task(sel_id, current_principal(o))
    st.markdown(f"**{md_escape(t.title)}** priority `{t.priority.value}`")
    badge(t.status.value)
    _next = {"draft": "Next step: click **Submit (draft -> pending)** under Actions.",
             "pending": "Next step: assign an agent, or wait until dependencies and approvals are met.",
             "ready": "Next step: assign an agent.",
             "assigned": "Next step: schedule an execution (Execution section below).",
             "review": "Next step: a reviewer completes or returns the task."}.get(t.status.value)
    if _next:
        st.info(_next)
    plain(t.description, "(no description)")
    cc = st.columns(2)
    cc[0].markdown("**Acceptance criteria**\n" + ("\n".join(f"- {md_escape(x)}" for x in t.acceptance_criteria) or "_none_"))
    cc[1].markdown("**Deliverables**\n" + ("\n".join(f"- {md_escape(x)}" for x in t.deliverables) or "_none_"))
    deps = o.tasks.deps.direct(t.id)
    st.caption(f"Depends on: {deps or 'nothing'}   |   Unmet: {o.tasks.deps.unmet(t.id) or 'none'}")
    life = reads(o).task_lifecycle(t.id)
    st.markdown("**Lifecycle:** " + "  ->  ".join(f"{'✅' if v else '⬜'} {k.replace('_', ' ')}" for k, v in life.items()))
    with st.expander("History"):
        table([h.model_dump() for h in o.tasks.history(t.id, current_principal(o))])
    execs = reads(o).task_executions(t.id)
    with st.expander(f"Executions ({len(execs)})"):
        table([{"id": e.id, "provider": e.provider, "status": e.status.value, "ai_executed": e.ai_executed,
                "verified": e.verified, "attested_by": e.attested_by, "verified_by": e.verified_by,
                "error": e.error} for e in execs], "No executions recorded.")

    actor = need_actor(o)
    if not actor:
        return
    st.markdown("**Actions**")
    a1, a2, a3 = st.columns(3)
    with a1:
        is_draft = t.status == TaskStatus.DRAFT
        if st.button("Submit (draft -> pending)", key="tk_submit", disabled=not is_draft,
                     help=None if is_draft else "Only draft tasks can be submitted."):
            if run_action(lambda: o.tasks.submit(t.id, actor), "Submitted"):
                st.rerun()
        if not is_draft:
            st.caption(f"Task #{t.id} is '{t.status.value}', not draft. Pick a draft task in the Task list above "
                       "(status is shown in brackets), or use Transition for other moves.")
        new_agent = st.selectbox("Assign to", agents, key="tk_assign_to")
        if st.button("Assign", key="tk_assign"):
            if run_action(lambda: o.tasks.assign(t.id, new_agent, actor), "Assigned"):
                st.rerun()
    with a2:
        new = st.selectbox("Move to", [s.value for s in TaskStatus], key="tk_move")
        appr = st.number_input("Approval id (gated tasks)", min_value=0, step=1, key="tk_appr")
        note = st.text_input("Note", key="tk_note")
        if st.button("Transition", key="tk_trans"):
            if run_action(lambda: o.tasks.transition(t.id, TaskStatus(new), actor, note, int(appr) or None),
                          "Status updated"):
                st.rerun()
    with a3:
        others = [x for x in o.tasks.list_tasks(project_id=t.project_id, principal=current_principal(o)) if x.id != t.id]
        if others:
            dep = select_obj("Add dependency on", others, key="tk_dep", format_func=lambda x: f"#{x.id} {x.title}")
            if st.button("Add dependency", key="tk_dep_btn"):
                if run_action(lambda: o.tasks.add_dependency(t.id, dep.id, actor), "Dependency added"):
                    st.rerun()
        if st.button("Refresh readiness", key="tk_refresh"):
            n = o.tasks.refresh(t.project_id, actor)
            st.success(f"{len(n)} task(s) promoted")
            st.rerun()
    result = st.text_area("Result notes", value=t.result, key="tk_result")
    if st.button("Save result notes", key="tk_save_result"):
        if run_action(lambda: o.tasks.set_result(t.id, result, actor), "Saved"):
            st.rerun()
    _deletion.task_controls(o, t, actor)

    if o.identity.is_valid(actor) and "change_governance" in o.identity.permissions_of(actor):
        with st.expander("Change approval requirement (owner only, audited, before work starts)"):
            cats = ["(none)"] + [c.value for c in ActionCategory]
            cur = t.approval_category.value if t.approval_category else "(none)"
            new_cat = st.selectbox("Requires approval for", cats, index=cats.index(cur), key="tk_gate_sel")
            why = st.text_input("Reason", key="tk_gate_why")
            if st.button("Apply approval requirement", key="tk_gate_apply"):
                if run_action(lambda: o.tasks.set_approval_requirement(
                        t.id, None if new_cat == "(none)" else ActionCategory(new_cat), actor, why),
                        "Approval requirement changed"):
                    st.rerun()

    st.markdown("**Execution** (nothing runs automatically)")
    e1, e2 = st.columns(2)
    with e1:
        prov = st.selectbox("Provider", [p["name"] for p in o.providers.list()], key="ex_prov")
        if st.button("Schedule execution", key="ex_sched"):
            if run_action(lambda: o.executions.schedule(t.id, prov, actor), "Execution scheduled"):
                st.rerun()
    with e2:
        if execs:
            ex = select_obj("Execution", execs, key="ex_sel", format_func=lambda e: f"#{e.id} {e.provider} [{e.status.value}]")
            if st.button("Run", key="ex_run"):
                if run_action(lambda: o.executions.run(ex.id, actor), "Run recorded"):
                    st.rerun()
            if ex.provider == "claude_assisted" and ex.status.value == "awaiting_human":
                with st.expander("Brief to run in Claude Code"):
                    st.code(ex.prompt)
                out = st.text_area("Paste the output Claude produced (you attest it)", key="ex_out")
                if st.button("Attest AI result", key="ex_attest"):
                    if run_action(lambda: o.executions.attest_ai_result(ex.id, out, actor), "Attested"):
                        st.rerun()
            if ex.status.value == "executed" and not ex.verified:
                vn = st.text_input("Verification note", key="ex_vnote")
                if st.button("Verify result", key="ex_verify"):
                    if run_action(lambda: o.executions.verify(ex.id, actor, vn), "Verified"):
                        st.rerun()
            if ex.output:
                with st.expander("Output"):
                    plain(ex.output)
