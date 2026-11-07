from pathlib import Path

import streamlit as st

from ..components.ui import page_header, current_principal, demo_notice, need_actor, project_picker, run_action, table


def render(o) -> None:
    page_header("Quality Reports")
    st.caption("Computed from recorded facts only. 'Verified' means a named human verified an execution result.")
    project = project_picker(o, "ql_proj", allow_all=True)
    pid = project.id if project else None
    if project is None:
        demo_notice(o)
    q = o.reports.quality_report(pid, principal=current_principal(o))
    c = st.columns(4)
    c[0].metric("Completed tasks", q["completed_tasks"])
    c[1].metric("…with execution record", q["completed_with_execution_record"])
    c[2].metric("…with verified result", q["completed_with_verified_result"])
    c[3].metric("AI-unverified memory", q["ai_unverified_memory_entries"])
    st.write("**Completed without verification:**", q["completed_without_verification"] or "none")
    st.write("**Failed tasks:**", q["failed_tasks"] or "none")
    st.write("**Open tasks lacking acceptance criteria:**", q["tasks_without_acceptance_criteria"] or "none")
    t = q["unity_tests"]
    st.subheader("Unity test results (ingested)")
    if t["runs"] == 0:
        st.caption("No Unity test results have been ingested. Nothing is implied about game quality.")
    else:
        st.write(f"{t['runs']} run(s): {t['passed']} passed, {t['failed']} failed of {t['total']} tests")
    actor = need_actor(o)
    if actor and project:
        with st.expander("Ingest a Unity test result file (NUnit XML)"):
            path = st.text_input("Path to TestResult.xml", key="ql_xml")
            if st.button("Ingest", key="ql_ingest") and path.strip():
                if run_action(lambda: o.unity.ingest_test_results(project.id, Path(path.strip()), actor), "Ingested"):
                    st.rerun()
    st.subheader("Studio report")
    rep = o.reports.studio_report(principal=current_principal(o))
    st.json(rep)
    if actor and st.button("Save reports as Markdown", key="ql_save"):
        def save():
            o.reports.save("quality_report", o.reports.to_markdown("Quality report", q), o.settings.reports_dir)
            o.reports.save("studio_report", o.reports.to_markdown("Studio report", rep), o.settings.reports_dir)
        run_action(save, f"Saved to {o.settings.reports_dir}")
