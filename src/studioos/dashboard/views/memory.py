"""Studio Memory: browse, full-text search, verification status, history, provenance, conflicts, supersede.
Only verified humans with the right permission can review, verify, resolve or supersede; agents can propose entries
(stored as agent_generated) but never certify them. Untrusted text is always shown as plain text."""
import json

import streamlit as st

from ...core.exceptions import StudioOSError
from ...core.models import MemoryScope
from ...memory.memory_manager import CATEGORIES
from ..components.ui import (reads, page_header, select_obj, badge, current_principal, md_escape, need_actor, plain, run_action, table,
                             visible_projects)

STATUSES = ["unverified", "agent_generated", "human_reviewed", "human_verified", "superseded"]


def render(o) -> None:
    page_header("Studio Memory")
    st.caption("Versioned knowledge with provenance. Project memory is isolated per project (and per membership); "
               "agent-written content stays 'agent_generated' until a human reviews it, and only a human with "
               "verify_memory can make it authoritative.")
    principal = current_principal(o)
    scope = st.radio("Scope", [s.value for s in MemoryScope], horizontal=True, key="mem_scope")
    project_id = agent_id = None
    if scope == "project":
        projects = visible_projects(o)
        if not projects:
            st.info("No projects are visible to you.")
            return
        project_id = select_obj("Project", projects, key="mem_proj", format_func=lambda p: f"#{p.id} {p.name}").id
    elif scope == "agent":
        agents = o.agents.list()
        if not agents:
            st.info("No agents registered.")
            return
        agent_id = select_obj("Agent", agents, key="mem_agent", format_func=lambda a: a.id).id
    actor = need_actor(o)

    tabs = st.tabs(["Browse and search", "Entry", "Conflicts"])
    with tabs[0]:
        entries = _browse(o, scope, project_id, agent_id, principal)
    with tabs[1]:
        _entry(o, scope, entries, project_id, agent_id, actor)
    with tabs[2]:
        _conflicts(o, project_id, actor)


def _browse(o, scope, project_id, agent_id, principal):
    c = st.columns([3, 2])
    q = c[0].text_input("Full-text search (keywords; ranked by relevance)", key="mem_q")
    status = c[1].selectbox("Verification status", ["any"] + STATUSES, key="mem_status")
    try:
        if q.strip():
            entries = o.memory.retrieve(project_id=project_id, agent_id=agent_id, keyword=q,
                                        include_studio=scope == "studio", include_superseded=True,
                                        include_expired=True, recent_first=False, limit=100, principal=principal)
            entries = [e for e in entries if e.scope.value == scope]
        else:
            entries = o.memory.list(MemoryScope(scope), project_id=project_id, agent_id=agent_id, principal=principal)
    except StudioOSError as e:                 # a denial or validation message is shown, never a crash
        st.error(md_escape(e, 500))
        return []
    if status != "any":
        entries = [e for e in entries if e.verification_status.value == status]
    table([{"id": e.id, "category": e.category, "key": e.key, "title": e.title, "version": e.version,
            "status": e.verification_status.value, "updated": e.updated_at} for e in entries],
          "No memory entries match.")
    due = reads(o).memory_due_for_review(project_id) if scope != "agent" else []
    if due:
        st.warning(f"{len(due)} entr{'y is' if len(due) == 1 else 'ies are'} due for review: "
                   + md_escape(", ".join(f"#{e.id}" for e in due[:20])))
    with st.expander("Create entry"):
        actor = need_actor(o)
        with st.form("mem_new"):
            cat = st.selectbox("Category", sorted(CATEGORIES[MemoryScope(scope)]), key="mn_cat")
            key = st.text_input("Key", key="mn_key")
            title = st.text_input("Title", key="mn_title")
            body = st.text_area("Content", key="mn_body")
            if st.form_submit_button("Create") and actor:
                if run_action(lambda: o.memory.create(MemoryScope(scope), cat, key, body, principal=actor, title=title,
                                                      project_id=project_id, agent_id=agent_id), "Created"):
                    st.rerun()
    return entries


def _entry(o, scope, entries, project_id, agent_id, actor) -> None:
    if not entries:
        st.caption("Select a scope with entries to inspect one.")
        return
    e = select_obj("Entry", entries, key="mem_sel",
                     format_func=lambda x: f"#{x.id} {x.category}/{x.key} [{x.verification_status.value}]")
    st.markdown(f"**{md_escape(e.title or e.key)}** v{e.version}")
    badge(e.verification_status.value)
    if e.superseded_by:
        st.warning(f"Superseded by entry #{e.superseded_by}.")
    plain(e.content)
    with st.expander("Provenance (who wrote it, how it was verified)", expanded=True):
        st.code(json.dumps(e.provenance, indent=2, default=str)[:3000], language="json")
        st.caption(f"Legacy trust field (derived): {md_escape(e.trust)}. Authority comes from the verification status.")
        table(o.memory.verification_history(e.id, current_principal(o)), "No verification changes yet.")
    with st.expander("Version history"):
        table([{"version": v.version, "by": v.updated_by, "note": v.note, "at": v.at} for v in o.memory.history(e.id, current_principal(o))])
    if not actor:
        return
    status = e.verification_status.value
    if status in ("unverified", "agent_generated"):
        note = st.text_input("Review note", key="mem_review_note")
        if st.button("Mark as human-reviewed (needs operate)", key="mem_review"):
            if run_action(lambda: o.memory.review(e.id, actor, note), "Reviewed"):
                st.rerun()
    if status in ("unverified", "agent_generated", "human_reviewed"):
        if st.button("Verify as authoritative (needs verify_memory)", key="mem_verify"):
            if run_action(lambda: o.memory.verify(e.id, actor), "Verified"):
                st.rerun()
    if status != "human_verified" and status != "superseded":
        new = st.text_area("Edit content", value=e.content, key=f"mem_edit_{e.id}_{e.version}")
        if st.button("Save new version", key="mem_save"):
            if run_action(lambda: o.memory.update(e.id, new, principal=actor, expected_version=e.version), "Saved"):
                st.rerun()
    else:
        st.caption("Authoritative and superseded entries cannot be edited; supersede them with a new entry.")
    others = [x for x in entries if x.id != e.id and x.verification_status.value != "superseded"]
    if others and status != "superseded":
        with st.expander("Supersede this entry (needs verify_memory)"):
            repl = select_obj("Replacement entry", others, key="mem_repl",
                                format_func=lambda x: f"#{x.id} {x.category}/{x.key}")
            note = st.text_input("Why", key="mem_sup_note")
            if st.button("Supersede", key="mem_supersede"):
                if run_action(lambda: o.memory.supersede(e.id, repl.id, actor, note), "Superseded (history kept)"):
                    st.rerun()


def _conflicts(o, project_id, actor) -> None:
    report = o.memory.conflict_report(project_id, principal=current_principal(o))
    if not report:
        st.success("No open conflicts.")
        return
    st.warning(f"{len(report)} open conflict(s). Detection is rule-based (same title, different content).")
    for c in report:
        with st.expander(f"Conflict #{c['conflict_id']}: {md_escape(c['description'], 120)}"):
            st.write(md_escape(c["recommendation"], 400))
            cols = st.columns(2)
            for col, side in zip(cols, c["entries"]):
                col.markdown(f"**#{side['id']} {md_escape(side['title'] or side['key'])}** v{side['version']}")
                col.write(f"{side['verification_status']} · by {md_escape(side['author'])}")
                col.text(side["content_excerpt"])
            if actor:
                keep = st.radio("Keep", [s["id"] for s in c["entries"]], horizontal=True, key=f"cf_keep_{c['conflict_id']}")
                note = st.text_input("Note (required to dismiss)", key=f"cf_note_{c['conflict_id']}")
                b = st.columns(2)
                if b[0].button("Resolve: keep the selected entry", key=f"cf_res_{c['conflict_id']}"):
                    if run_action(lambda c=c, keep=keep, note=note: o.memory.resolve_conflict(c["conflict_id"], actor, keep, note),
                                  "Resolved (the other entry is superseded, nothing deleted)"):
                        st.rerun()
                if b[1].button("Dismiss (not a real conflict)", key=f"cf_dis_{c['conflict_id']}"):
                    if run_action(lambda c=c, note=note: o.memory.dismiss_conflict(c["conflict_id"], actor, note), "Dismissed"):
                        st.rerun()
