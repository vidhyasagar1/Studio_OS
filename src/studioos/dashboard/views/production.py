"""Production and Unity: registration, inspection, manifests, assets, builds/tests, deliverables, gates, release.
The page only calls services; all authorization and rules live there."""
import streamlit as st

from ...integrations.unity.registry import ASSET_STATUSES
from ...production.deliverables import TYPES
from . import _deletion
from ..components.ui import (page_header, select_obj, badge, current_principal, md_escape, need_actor, plain, project_picker, run_action, table)


def render(o) -> None:
    page_header("Production and Unity")
    st.caption("Unity integration is limited to StudioOS-registered projects inside approved folders. Unity execution is "
               "disabled unless explicitly configured; nothing here publishes anything.")
    project = project_picker(o, "pr_proj")
    if project is None:
        return
    actor = need_actor(o)
    tabs = st.tabs(["Unity project", "Assets", "Builds and tests", "Deliverables", "Quality gates", "Release"])
    with tabs[0]:
        _unity(o, project, actor)
    with tabs[1]:
        _assets(o, project, actor)
    with tabs[2]:
        _runs(o, project, actor)
    with tabs[3]:
        _deliverables(o, project, actor)
    with tabs[4]:
        _gates(o, project, actor)
    with tabs[5]:
        _release(o, project, actor)


def _unity(o, project, actor) -> None:
    R = o.reads(current_principal(o))              # backend-enforced project visibility
    rec = R.unity_project(project.id)
    st.write("**Allowed Unity folders:** " + ", ".join(md_escape(str(r)) for r in o.fs.roots("unity")))
    if rec is None:
        st.info("No Unity project is registered for this project.")
        path = st.text_input("Absolute path of the Unity project folder", key="pr_path")
        if actor and st.button("Register Unity project", key="pr_register") and path.strip():
            if run_action(lambda: o.unity_registry.register(project.id, path.strip(), actor), "Registered"):
                st.rerun()
        return
    c = st.columns(4)
    c[0].metric("Editor version", rec.editor_version)
    c[1].metric("Status", rec.status)
    c[2].metric("Health", rec.health)
    c[3].metric("Last inspected", rec.last_inspected_at or "never")
    st.write("**Path:** " + md_escape(rec.path) + "  \n**Owner:** " + md_escape(rec.owner))
    if rec.health_detail:
        st.warning(md_escape(rec.health_detail, 500))
    if actor and st.button("Inspect project (read-only)", key="pr_inspect"):
        if run_action(lambda: o.unity_registry.inspect(project.id, actor), "Inspection stored"):
            st.rerun()
    ins = rec.inspection
    if not ins:
        st.caption("Not inspected yet.")
        return
    st.subheader("Validation")
    table(ins.get("validation", []), "No validation issues.")
    st.subheader("Scene manifest")
    table(ins.get("scenes", []), "No scenes found.")
    st.subheader("Asset manifest (from disk)")
    a = ins.get("assets", {})
    st.write(f"{a.get('total_assets', 0)} files; by category: {md_escape(a.get('by_category', {}), 500)}")
    st.subheader("C# inventory (basic parsing, not semantic analysis)")
    cs = ins.get("csharp", {})
    st.write(f"{cs.get('script_count', 0)} scripts, {cs.get('type_count', 0)} types, "
             f"{len(cs.get('dependencies', {}))} scripts with in-project dependencies")
    table([{"script": s["path"], "types": ", ".join(s["types"])} for s in cs.get("scripts", [])], "No scripts.")
    st.subheader("Packages")
    table([{"package": k, "version": v} for k, v in ins.get("packages", {}).items()], "No package manifest data.")


def _assets(o, project, actor) -> None:
    R = o.reads(current_principal(o))              # backend-enforced project visibility
    rows = R.unity_assets(project.id)
    st.caption("An asset listed here is a plan. It is only 'imported' after its file is found inside the registered "
               "Unity project; review and approval are human decisions.")
    table([{"id": a.id, "name": a.name, "type": a.asset_type, "status": a.status, "review": a.review_state,
            "file verified": a.file_verified, "location": a.location, "version": a.version} for a in rows],
          "No assets planned yet.")
    if not actor:
        return
    with st.expander("Plan an asset"):
        name = st.text_input("Asset name", key="as_name")
        typ = st.text_input("Asset type (texture, model, audio, ...)", key="as_type")
        if st.button("Add asset", key="as_add"):
            if run_action(lambda: o.unity_registry.add_asset(project.id, name, typ, actor), "Asset planned"):
                st.rerun()
    if rows:
        with st.expander("Change an asset's status"):
            a = select_obj("Asset", rows, format_func=lambda x: f"#{x.id} {x.name} ({x.status})"[:100], key="as_sel")
            new = st.selectbox("New status", ASSET_STATUSES, key="as_new")
            loc = st.text_input("File location inside the Unity project (needed for 'imported')", key="as_loc")
            if st.button("Apply", key="as_apply"):
                if run_action(lambda: o.unity_registry.set_asset_status(a.id, new, actor, location=loc or None),
                              "Asset updated"):
                    st.rerun()


def _runs(o, project, actor) -> None:
    R = o.reads(current_principal(o))              # backend-enforced project visibility
    stt = o.unity_runner.status()
    (st.success if stt["operational"] else st.info)("Unity execution: " + md_escape(stt["reason"]))
    runs = R.unity_runs(project.id)
    table([{"id": r.id, "kind": r.kind, "status": r.status, "target": r.build_target or r.configuration,
            "unity": r.unity_version, "exit": r.exit_code, "errors": r.errors, "warnings": r.warnings,
            "tests": f"{r.test_passed}/{r.test_total}" if r.test_total is not None else "",
            "started": r.started_at, "finished": r.finished_at, "detail": r.detail} for r in runs],
          "No Unity runs recorded.")
    if actor and stt["operational"] and R.unity_project(project.id):
        open_tasks = [x for x in o.tasks.list_tasks(project_id=project.id, principal=current_principal(o))
                      if x.status.value not in ("completed", "cancelled") and not x.archived_at]
        if not open_tasks:
            st.info("Create an open task for this project first: every Unity run must belong to a task.")
        else:
            task = select_obj("Task this run belongs to", open_tasks, key="ru_task",
                                format_func=lambda x: f"#{x.id} {x.title}"[:100])
            c1, c2 = st.columns(2)
            if c1.button("Run build (Windows64, Release)", key="ru_build"):
                if run_action(lambda: o.unity_runner.run_build(project.id, actor, task_id=task.id),
                              "Build finished - see status above"):
                    st.rerun()
            if c2.button("Run EditMode tests", key="ru_tests"):
                if run_action(lambda: o.unity_runner.run_tests(project.id, actor, task_id=task.id),
                              "Tests finished - see status above"):
                    st.rerun()
    st.subheader("Manually recorded builds and ingested test files")
    table([b.model_dump() for b in R.unity_builds(project.id)], "No manually recorded builds.")
    table([t.model_dump() for t in R.unity_test_runs(project.id)], "No ingested test result files.")


def _deliverables(o, project, actor) -> None:
    R = o.reads(current_principal(o))              # backend-enforced project visibility
    items = R.deliverables(project.id)
    table([{"id": d.id, "type": d.type, "title": d.title, "status": d.status, "version": d.current_version,
            "approved version": d.approved_version, "agent": d.agent_id, "task": d.task_id} for d in items],
          "No deliverables yet.")
    st.caption("Task completion is not acceptance: only a human review approves a deliverable, and approved content is "
               "never replaced silently.")
    unaccepted = R.unaccepted_completed_tasks(project.id)
    if unaccepted:
        st.warning(f"{len(unaccepted)} completed task(s) have deliverables that are not approved.")
        table(unaccepted)
    if actor:
        with st.expander("Create a deliverable"):
            typ = st.selectbox("Type", TYPES, key="dl_type")
            title = st.text_input("Title", key="dl_title")
            body = st.text_area("Content", key="dl_body")
            if st.button("Create draft", key="dl_create"):
                if run_action(lambda: o.deliverables.create(project.id, typ, title, actor, content=body), "Draft created"):
                    st.rerun()
    if not items:
        return
    d = select_obj("Open deliverable", items, format_func=lambda x: f"#{x.id} {x.title} [{x.status}]"[:100], key="dl_sel")
    badge(d.status)
    for v in R.deliverable_versions(d.id):
        with st.expander(f"Version {v.version} by {md_escape(v.author)} ({v.author_type})"):
            plain(v.content or v.location)
    st.write("**Review history**")
    table(R.deliverable_reviews(d.id), "No reviews yet.")
    if not actor:
        return
    note = st.text_input("Review note", key="dl_note")
    c = st.columns(4)
    if d.status == "draft" and c[0].button("Submit for review", key="dl_submit"):
        if run_action(lambda: o.deliverables.submit(d.id, actor, note), "Submitted"):
            st.rerun()
    if d.status == "in_review":
        for i, (label, dec) in enumerate((("Approve", "approved"), ("Request revision", "revision_requested"),
                                          ("Reject", "rejected"))):
            if c[i].button(label, key=f"dl_{dec}"):
                if run_action(lambda dec=dec: o.deliverables.review(d.id, dec, actor, note), f"{label}: done"):
                    st.rerun()
    if d.status == "approved" and c[0].button("Re-open for revision", key="dl_reopen"):
        if run_action(lambda: o.deliverables.request_revision_of_approved(d.id, actor, note), "Re-opened"):
            st.rerun()


def _gates(o, project, actor) -> None:
    R = o.reads(current_principal(o))              # backend-enforced project visibility
    st.caption("Each gate has measurable criteria computed from stored evidence. A gate never passes on task status alone.")
    for g in R.quality_status(project.id):
        with st.expander(f"{g.gate_type.replace('_', ' ')} - {g.status}", expanded=g.status == "failed"):
            table(g.results or [{"id": c["id"], "description": c["description"], "passed": None, "detail": "not evaluated"}
                                for c in g.criteria])
            if actor and st.button("Evaluate now", key=f"qg_{g.gate_type}"):
                if run_action(lambda gt=g.gate_type: o.quality.evaluate(project.id, gt, actor), "Evaluated"):
                    st.rerun()


def _release(o, project, actor) -> None:
    R = o.reads(current_principal(o))              # backend-enforced project visibility
    st.warning("StudioOS prepares releases; it never publishes. 'approved for publish' only records a human decision.")
    plans = R.releases(project.id)
    table([{"id": p.id, "version": p.version, "status": p.status, "build run": p.build_run_id,
            "approval": p.approval_id} for p in plans], "No release plans yet.")
    if actor:
        v = st.text_input("New release version (e.g. 1.0.0)", key="rl_ver")
        if st.button("Create release plan", key="rl_create"):
            if run_action(lambda: o.releases.create(project.id, v, actor), "Plan created"):
                st.rerun()
    if not plans:
        return
    plan = select_obj("Release plan", plans, format_func=lambda p: f"{p.version} [{p.status}]", key="rl_sel")
    _deletion.release_plan_controls(o, plan, actor)
    ready = R.release_readiness(plan.id)
    (st.success if ready["ready"] else st.error)("Ready for candidate" if ready["ready"] else "Not ready")
    for b in ready["blockers"]:
        st.write("- " + md_escape(b))
    for key, item in plan.checklist.items():
        done = st.checkbox(md_escape(item["label"]), value=item["done"], key=f"rl_{plan.id}_{key}",
                           disabled=actor is None)
        if actor and done != item["done"]:
            if run_action(lambda k=key, d=done: o.releases.set_item(plan.id, k, d, actor), "Checklist updated"):
                st.rerun()
    if actor:
        runs = [r for r in R.unity_runs(project.id, "build") if r.status == "succeeded"]
        if runs:
            r = select_obj("Attach a verified build", runs, format_func=lambda x: f"run #{x.id} {x.finished_at}", key="rl_run")
            if st.button("Attach build", key="rl_attach"):
                if run_action(lambda: o.releases.attach_build(plan.id, r.id, actor), "Build attached"):
                    st.rerun()
        c = st.columns(3)
        if c[0].button("Mark release candidate", key="rl_cand"):
            if run_action(lambda: o.releases.mark_candidate(plan.id, actor), "Candidate"):
                st.rerun()
        if c[1].button("Request release approval", key="rl_req"):
            if run_action(lambda: o.releases.request_release_approval(plan.id, actor), "Approval requested (Approval Center)"):
                st.rerun()
        if c[2].button("Record approval as cleared", key="rl_clear"):
            if run_action(lambda: o.releases.clear_for_publish(plan.id, actor), "Recorded (nothing was published)"):
                st.rerun()
