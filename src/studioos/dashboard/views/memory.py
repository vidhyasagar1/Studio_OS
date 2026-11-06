import streamlit as st

from ...core.models import MemoryScope
from ...memory.memory_manager import CATEGORIES
from ..components.ui import badge, md_escape, need_actor, plain, run_action, table


def render(o) -> None:
    st.header("Studio Memory")
    st.caption("Versioned knowledge with provenance. Project memory is isolated per project; agent-authored "
               "content stays 'ai_unverified' until a human verifies it.")
    scope = st.radio("Scope", [s.value for s in MemoryScope], horizontal=True, key="mem_scope")
    project_id = agent_id = None
    if scope == "project":
        projects = o.tasks.list_projects()
        if not projects:
            st.info("Create a project first.")
            return
        project_id = st.selectbox("Project", projects, key="mem_proj", format_func=lambda p: f"#{p.id} {p.name}").id
    elif scope == "agent":
        agents = o.agents.list()
        if not agents:
            st.info("No agents registered.")
            return
        agent_id = st.selectbox("Agent", agents, key="mem_agent", format_func=lambda a: a.id).id
    q = st.text_input("Search", key="mem_q")
    entries = o.memory.list(MemoryScope(scope), project_id=project_id, agent_id=agent_id)
    if q:
        hits = {e.id for e in o.memory.search(q, project_id=project_id, agent_id=agent_id,
                                              include_studio=scope == "studio")}
        entries = [e for e in entries if e.id in hits]
    table([{"id": e.id, "category": e.category, "key": e.key, "title": e.title, "version": e.version,
            "trust": e.trust, "updated": e.updated_at} for e in entries], "No memory entries here yet.")
    if scope == "project":
        conflicts = o.memory.find_conflicts(MemoryScope.PROJECT, project_id)
        for group in conflicts:
            st.warning("Possible conflict: entries share the title "
                       f"'{md_escape(group[0].title)}' but differ: " + ", ".join(md_escape(e.key) for e in group))
    actor = need_actor(o)
    if entries:
        e = st.selectbox("Entry", entries, key="mem_sel", format_func=lambda x: f"#{x.id} {x.category}/{x.key}")
        st.markdown(f"**{md_escape(e.title or e.key)}** v{e.version}")
        badge(e.trust)
        st.caption(md_escape(f"provenance: {e.provenance}", 600))
        plain(e.content)
        with st.expander("Version history"):
            table([{"version": v.version, "by": v.updated_by, "note": v.note, "at": v.at} for v in o.memory.history(e.id)])
        if actor:
            new = st.text_area("Edit content", value=e.content, key=f"mem_edit_{e.id}_{e.version}")
            if st.button("Save new version", key="mem_save"):
                if run_action(lambda: o.memory.update(e.id, new, principal=actor, expected_version=e.version),
                              "Saved"):
                    st.rerun()
            if e.trust == "ai_unverified" and st.button("Verify (I reviewed this)", key="mem_verify"):
                if run_action(lambda: o.memory.verify(e.id, actor), "Verified"):
                    st.rerun()
    with st.expander("Create entry"):
        with st.form("mem_new"):
            cat = st.selectbox("Category", sorted(CATEGORIES[MemoryScope(scope)]), key="mn_cat")
            key = st.text_input("Key", key="mn_key")
            title = st.text_input("Title", key="mn_title")
            body = st.text_area("Content", key="mn_body")
            if st.form_submit_button("Create") and actor:
                if run_action(lambda: o.memory.create(MemoryScope(scope), cat, key, body, principal=actor,
                                                      title=title, project_id=project_id, agent_id=agent_id),
                              "Created"):
                    st.rerun()
