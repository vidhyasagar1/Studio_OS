"""Workflow run outcomes (continue / skip / bounded rework), checkpoints and definition versions."""
from __future__ import annotations

import streamlit as st

from ...core.exceptions import StudioOSError
from ...core.models import TaskStatus
from ..components.ui import reads, md_escape, run_action, table


def outcomes(o, run, prog, actor) -> None:
    st.subheader("Stage outcomes and checkpoints")
    try:
        wf = o.workflow_registry.get(run.workflow_id)
    except StudioOSError:
        wf = None
    recorded = {x["stage_id"] for x in reads(o).workflow_outcomes(run.id)}
    options = []
    if wf is not None and wf.version == run.workflow_version:
        for s in prog["stages"]:
            base = s["stage"].split("#")[0]
            if s["status"] == "completed" and s["stage"] not in recorded and wf.stage(base).outcomes:
                options.append((s["stage"], sorted(wf.stage(base).outcomes)))
    done = reads(o).workflow_outcomes(run.id)
    table([{"stage": x["stage_id"], "outcome": x["outcome"], "action": x["action"], "by": x["recorded_by"], "note": x["note"],
            "effect": str({k: v for k, v in x["details"].items()})} for x in done], "No outcomes recorded for this run.")
    if actor and options:
        st.caption("Recording an outcome decides what happens next (continue, skip later stages, or redo work as new tasks). "
                   "It needs review rights, is permanent, and rework is limited.")
        stage = st.selectbox("Completed stage", options, key="wo_stage", format_func=lambda x: x[0])
        outcome = st.selectbox("Outcome", stage[1], key="wo_outcome")
        note = st.text_input("Note (why)", key="wo_note", max_chars=1000)
        if st.button("Record outcome", key="wo_record"):
            if run_action(lambda: o.workflows.record_outcome(run.id, stage[0], outcome, actor, note), "Outcome recorded"):
                st.rerun()
    elif options:
        st.caption("Sign in as an operator with review rights to record outcomes.")
    cps = reads(o).workflow_checkpoints(run.id)
    table([{"at": c["at"], "by": c["actor"], "label": c["label"], "status": c["status"], "completed": f"{c['completed']}/{c['total']}"}
           for c in reversed(cps)], "No checkpoints yet.")
    if actor:
        label = st.text_input("Checkpoint label", key="wo_cp_label", max_chars=200)
        if st.button("Record a checkpoint", key="wo_cp"):
            if run_action(lambda: o.workflows.checkpoint(run.id, actor, label), "Checkpoint recorded"):
                st.rerun()


def definitions(o, actor) -> None:
    st.subheader("Workflow definitions (administration)")
    st.caption("Definitions are YAML files stored immutably per version and content hash; a run is tied to the version it started from. "
               "Persisting records the current definitions (needs governance rights); editing definitions is done in the files.")
    rows = []
    for d in o.workflow_registry.list():
        versions = o.workflows.definition_versions(d.id)
        rows.append({"id": d.id, "loaded version": d.version, "hash": d.content_hash, "stages": len(d.stages),
                     "with outcomes": sum(1 for s in d.stages if s.outcomes),
                     "persisted versions": ", ".join(v["version"] for v in versions)})
    table(rows)
    if actor and st.button("Persist the current definitions (governance)", key="wf_persist"):
        run_action(lambda: o.workflows.register_definitions(actor),
                   "Definitions persisted (a changed definition adds a new immutable row)")
