"""Agent messages (read-only for people). Agents message each other through the runtime; a person can read the conversation of one agent
for the projects they may view. Message text is untrusted agent output and is shown verbatim as plain text."""
from __future__ import annotations

import streamlit as st

from ...core.exceptions import StudioOSError
from ..components.ui import select_obj, current_principal, md_escape, plain, table


def render(o, agent) -> None:
    principal = current_principal(o)
    if principal is None:
        st.info("Sign in to read agent messages.")
        return
    st.caption("Only messages that belong to projects you can view are shown. People do not send agent messages: agents do, "
               "through the runtime, and a message never changes any state.")
    for direction in ("inbox", "sent"):
        try:
            rows = o.messaging.visible_messages(principal, agent.id, direction)
        except StudioOSError as e:
            st.error(md_escape(e, 300))
            return
        st.markdown(f"**{direction.title()}** ({len(rows)})")
        table([{"id": m.id, "kind": m.kind, "from": m.from_agent, "to": m.to_agent, "project": m.project_id, "task": m.task_id,
                "subject": m.subject, "at": m.created_at} for m in rows], "Nothing visible to you.")
        if rows:
            pick = select_obj("Read a message", rows, key=f"msg_{direction}_{agent.id}",
                                format_func=lambda m: f"#{m.id} {m.kind}: {m.subject}"[:100])
            plain(pick.body)
