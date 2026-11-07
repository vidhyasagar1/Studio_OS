"""Shared dashboard helpers.

SECURITY: every piece of data shown here may be attacker-influenced (task titles, project names,
approval subjects written by agents, memory text, AI output). Therefore:
  * untrusted text NEVER goes through `unsafe_allow_html`; the only such call is the static CSS below;
  * text embedded in Markdown is escaped with `md_escape` (no links, images, HTML or emphasis);
  * long-form untrusted content is shown with `st.text` / `st.code` (plain text);
  * status indicators use native `st.badge`.
"""
from __future__ import annotations

import re
from typing import Callable, Optional

import streamlit as st

from ...core import correlation
from ...core.exceptions import StudioOSError
from ...core.identity import Permission, Principal
from ...core.models import Project

CSS = """
<style>
.block-container {padding-top: 1.6rem; max-width: 1400px;}
div[data-testid="stMetric"] {background:#161B26; border:1px solid #262D3D; border-radius:12px; padding:12px 16px;}
</style>
"""

BADGE_COLORS = {"completed": "green", "failed": "red", "cancelled": "gray", "blocked": "orange",
                "in_progress": "blue", "review": "violet", "active": "green", "inactive": "gray",
                "running": "blue", "paused": "orange", "pending": "yellow", "approved": "green",
                "rejected": "red", "expired": "gray", "human": "green", "ai_unverified": "orange",
                "system": "blue", "ready": "green", "busy": "blue", "disabled": "gray", "error": "red",
                "registered": "gray", "agent_generated": "orange", "human_reviewed": "blue",
                "human_verified": "green", "superseded": "gray", "unverified": "gray"}
_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!|>~<&$:])")
MAX_INLINE = 300


def md_escape(value: object, limit: int = MAX_INLINE) -> str:
    """Make arbitrary text inert inside Markdown: no HTML, links, images, emphasis, math or emoji codes."""
    text = " ".join(str(value if value is not None else "").split())      # single line
    if len(text) > limit:
        text = text[:limit] + "..."
    return _MD_SPECIAL.sub(r"\\\1", text)


def inject_css() -> None:
    st.markdown(CSS, unsafe_allow_html=True)       # the ONLY unsafe_allow_html use: a static constant


def badge(text: object) -> None:
    label = str(text)
    st.badge(label[:40], color=BADGE_COLORS.get(label, "gray"))


def heading(text: object, level: int = 3) -> None:
    {1: st.title, 2: st.header, 3: st.subheader}.get(level, st.subheader)(md_escape(text))


def plain(text: object, empty: str = "(none)") -> None:
    """Show long untrusted text verbatim (never interpreted as Markdown/HTML)."""
    value = str(text or "")
    st.text(value if value.strip() else empty)


def note(text: str) -> None:
    st.caption(md_escape(text, 600))


def current_principal(o) -> Optional[Principal]:
    """The signed-in operator's principal if it is still valid, else None (and the session is cleared)."""
    p = st.session_state.get("principal")
    if p is None:
        return None
    if not o.identity.is_valid(p):
        st.session_state.pop("principal", None)
        return None
    return p


def need_actor(o) -> Optional[Principal]:
    """Return a verified principal allowed to make changes, or explain why changes are disabled."""
    p = current_principal(o)
    if p is None:
        st.warning("Sign in (sidebar) to make changes. Every change is attributed to a verified operator.")
        return None
    if Permission.OPERATE.value not in o.identity.permissions_of(p):
        st.info(f"{md_escape(p.id)} has the '{p.role}' role: read-only.")
        return None
    return p


def operator_or_none(o) -> Optional[Principal]:
    """Signed-in principal that may make changes, without nagging (for optional controls)."""
    p = current_principal(o)
    if p is not None and Permission.OPERATE.value in o.identity.permissions_of(p):
        return p
    return None


def run_action(fn: Callable[[], object], success: str = "Done.") -> bool:
    """Run a service call, showing domain errors (escaped) instead of crashing the page."""
    try:
        with correlation.scope():                      # one correlation id ties together every audit event of this click
            fn()
    except StudioOSError as e:
        st.error(md_escape(e, 500))
        return False
    st.success(success)
    return True


def demo_banner(project: Optional[Project]) -> None:
    if project is not None and project.is_demo:
        st.warning('DEMO DATA - illustrative planning data created by "Load demo data". '
                   "No work shown for this project has been executed.")


def demo_notice(o) -> bool:
    """Warn when aggregated views include DEMO projects. Returns True if any exist."""
    demos = [p for p in o.tasks.list_projects() if p.is_demo]
    if demos:
        st.warning("DEMO DATA is included in this view (" + ", ".join(f"project #{p.id}" for p in demos)
                   + "). Demo tasks are planned only; nothing shown for them has been executed.")
    return bool(demos)


def visible_projects(o) -> list[Project]:
    """Projects the signed-in operator may at least view (members-only projects are hidden from non-members;
    signed-out visitors see only open projects)."""
    projects = o.tasks.list_projects()
    ids = set(o.access.visible_project_ids(current_principal(o), [p.id for p in projects]))
    return [p for p in projects if p.id in ids]


def project_picker(o, key: str, allow_all: bool = False) -> Optional[Project]:
    projects = visible_projects(o)
    if not projects:
        st.info("No projects are visible to you. Create one on the Projects page, or ask a project owner for access.")
        return None
    options: list = ([None] if allow_all else []) + projects
    chosen = st.selectbox(
        "Project", options, key=key,
        format_func=lambda p: "All projects" if p is None else f"{'[DEMO] ' if p.is_demo else ''}#{p.id} {p.name}"[:120])
    demo_banner(chosen)
    return chosen


def table(rows: list[dict], empty: str = "Nothing to show yet.") -> None:
    if not rows:
        st.caption(empty)
    else:
        st.dataframe(rows, hide_index=True, width="stretch")


def lines(text: str) -> list[str]:
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
