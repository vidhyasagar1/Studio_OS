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
import time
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
div[data-testid="stMetricLabel"] {opacity:.8;}
div[data-testid="stExpander"] {border-radius:10px;}
div[data-testid="stForm"] {border-radius:12px; padding:1rem 1.2rem;}
div.stButton > button, div[data-testid="stFormSubmitButton"] > button {border-radius:8px; font-weight:600;}
[class*="st-key-del_"] button {border-color:#B3261E; color:#E5736B;}
[class*="st-key-del_"] button:hover {background:#B3261E; color:#FFFFFF; border-color:#B3261E;}
[class*="st-key-del_"] button:disabled {opacity:.45;}
div.stButton > button:disabled {opacity:.45;}
h2 {padding-bottom:.2rem;}
.st-key-kanban [data-testid="stHorizontalBlock"] {flex-wrap:nowrap !important; overflow-x:auto; gap:1rem; padding-bottom:.9rem; align-items:flex-start;}
.st-key-kanban [data-testid="stColumn"] {flex:0 0 280px !important; width:280px !important; min-width:280px !important;
    background:#10141d; border:1px solid #262D3D; border-radius:12px; padding:.75rem;}
.st-key-kanban [data-testid="stColumn"] [data-testid="stVerticalBlockBorderWrapper"] {background:#1a2030; border-radius:10px;}
.st-key-kanban p {overflow-wrap:anywhere;}
</style>
"""

PAGE_HELP = {
    "Agent Workforce": "Who is on the team, what each agent may do, and their messages. Agents are definitions, not running AIs.",
    "Approval Center": "Decisions that need a verified human. Nothing gated proceeds without an approval here.",
    "Budget Management": "Budgets, reservations and recorded spend. Spend needs headroom plus a scoped approval.",
    "Governance Overview": "What is waiting on a human across the projects you can see.",
    "Studio Memory": "Shared knowledge. Human-verified entries are authoritative; AI-written entries stay unverified.",
    "Production and Unity": "Assets, build runs, deliverables and release plans. Nothing is published automatically.",
    "Projects": "Create projects and manage who can access them.",
    "Quality Reports": "Test and review evidence for deliverables.",
    "Reports and Settings": "Generated reports and read-only configuration.",
    "Security and Access": "Operators, sign-in failures, permission denials and project membership.",
    "Settings": "Read-only configuration. Secrets are never shown.",
    "Scheduler and Studio Director": "Plan and run work step by step. The scheduler is sequential; the director only proposes.",
    "System Health": "Database, backups, audit chain and component checks.",
    "Task Management": "Create tasks, submit them, assign agents and track progress. Changes need a signed-in operator (sidebar).",
    "Workflow Management": "Multi-stage workflows and their runs.",
}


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


def page_header(title: str) -> None:
    """Consistent page title with a one-line purpose, so every page explains itself."""
    st.header(title)
    flash = st.session_state.pop("_flash", None)
    slot = st.empty()                    # ALWAYS present: a message appearing/disappearing here must not shift the elements below it,
    if flash and time.monotonic() - flash[1] < 5:                # or Streamlit resets the selected tab to the first one (B14)
        slot.success(md_escape(flash[0], 200))                   # the rerun that follows a successful action is immediate
    if title in PAGE_HELP:
        st.caption(PAGE_HELP[title])


def plain(text: object, empty: str = "(none)") -> None:
    """Show long untrusted text verbatim (never interpreted as Markdown/HTML)."""
    value = str(text or "")
    st.text(value if value.strip() else empty)


def note(text: str) -> None:
    st.caption(md_escape(text, 600))


def reads(o):
    """Principal-bound reads of project data (project visibility enforced in the backend, see studio/scoped_reads.py)."""
    return o.reads(current_principal(o))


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
    st.session_state["_flash"] = (success, time.monotonic())     # re-shown after the immediate st.rerun() that callers do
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


def select_id(label, ids, key, format_func=str, **kw):
    """selectbox over ids that KEEPS the user's choice when the option labels change.

    Streamlit derives a selectbox's identity from its formatted option labels. Labels such as "#5 [draft] Title" change when the
    status changes, which made Streamlit treat it as a new widget and fall back to the first option (the user's task "jumped" to
    another one on the next click). The chosen id is remembered separately and fed back as the default index each run."""
    ids = list(ids)
    memory = f"_sel_{key}"
    stored = st.session_state.get(memory)
    index = ids.index(stored) if stored in ids else 0
    chosen = st.selectbox(label, ids, index=index, key=key, format_func=format_func, **kw)
    st.session_state[memory] = chosen
    return chosen


def select_obj(label, options, key, format_func=str, **kw):
    """selectbox over objects that keeps the selection by stable id (see select_id). Falls back to a plain selectbox for options
    without a unique id."""
    options = list(options)

    def ident(x):
        if x is None:
            return None
        if isinstance(x, dict):
            return x.get("id")
        return getattr(x, "id", None)
    ids = [ident(x) for x in options]
    if any(i is None and x is not None for i, x in zip(ids, options)) or len(set(ids)) != len(ids):
        return st.selectbox(label, options, key=key, format_func=format_func, **kw)
    by = dict(zip(ids, options))
    return by[select_id(label, ids, key, lambda i: format_func(by[i]), **kw)]


def project_picker(o, key: str, allow_all: bool = False) -> Optional[Project]:
    projects = visible_projects(o)
    if not projects:
        st.info("No projects are visible to you. Create one on the Projects page, or ask a project owner for access.")
        return None
    options: list = ([None] if allow_all else []) + projects
    chosen = select_obj(
        "Project", options, key=key,
        format_func=lambda p: "All projects" if p is None else f"{'[DEMO] ' if p.is_demo else ''}#{p.id} {p.name}"[:120])
    demo_banner(chosen)
    return chosen


def _uniform_columns(rows: list[dict]) -> list[dict]:
    """A column that mixes bool/int/str makes Arrow conversion fail (and log errors): show such columns as text."""
    mixed = set()
    for key in {k for r in rows for k in r}:
        kinds = {type(r.get(key)) for r in rows if r.get(key) is not None}
        if len(kinds) > 1 and kinds != {int, float}:
            mixed.add(key)
    if not mixed:
        return rows
    return [{k: (None if v is None else str(v)) if k in mixed else v for k, v in r.items()} for r in rows]


def table(rows: list[dict], empty: str = "Nothing to show yet.") -> None:
    if not rows:
        st.caption(empty)
    else:
        st.dataframe(_uniform_columns(rows), hide_index=True, width="stretch")


def lines(text: str) -> list[str]:
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
