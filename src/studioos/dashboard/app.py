"""StudioOS dashboard.  Run: streamlit run src/studioos/dashboard/app.py  (see scripts/run_dashboard.bat)

Authentication: operators sign in with a passphrase (configured via the CLI `operator-add`).
The dashboard keeps the signed principal in the session; it is re-verified on every governed call.
It listens on localhost only and has no remote-access hardening - do not expose it on a network.
"""
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[2])
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import streamlit as st  # noqa: E402

from studioos.core.config import load_settings  # noqa: E402
from studioos.core.exceptions import AuthenticationError  # noqa: E402
from studioos.core.logging_config import setup_logging  # noqa: E402
from studioos.dashboard.components.ui import current_principal, inject_css, md_escape  # noqa: E402
from studioos.dashboard.views import (agents, approvals, budget, governance_overview, memory,  # noqa: E402
                                      overview, production, projects, reports_settings, security_access,
                                      studio_control, system_health, tasks, workflows)
from studioos.studio.orchestrator import StudioOrchestrator  # noqa: E402

st.set_page_config(page_title="StudioOS", page_icon="🎮", layout="wide")


@st.cache_resource
def get_orchestrator() -> StudioOrchestrator:
    s = load_settings()
    setup_logging(s.log_level, s.log_dir)
    return StudioOrchestrator.from_settings(s)


def _page(module, title: str, path: str, default: bool = False):
    def run() -> None:
        module.render(get_orchestrator())
    run.__name__ = f"page_{path}"
    return st.Page(run, title=title, url_path=path, default=default)


def sidebar_auth(o: StudioOrchestrator) -> None:
    principal = current_principal(o)
    if principal is not None:
        st.sidebar.success(f"Signed in: {md_escape(principal.id)} ({principal.role})")
        if st.sidebar.button("Sign out", key="signout"):
            o.identity.revoke_session(principal)
            st.session_state.pop("principal", None)
            st.rerun()
        return
    if o.identity.operator_count() == 0:
        st.sidebar.warning("No operators exist yet. Create the first owner from a terminal:\n\n"
                           "`python -m studioos.studio.main operator-add <name>`")
        return
    with st.sidebar.form("signin"):
        name = st.text_input("Operator name", key="signin_name")
        secret = st.text_input("Passphrase", type="password", key="signin_secret")
        if st.form_submit_button("Sign in"):
            try:
                st.session_state["principal"] = o.identity.authenticate(name, secret)
                st.rerun()
            except AuthenticationError as e:
                st.sidebar.error(md_escape(e))


inject_css()
orchestrator = get_orchestrator()
st.sidebar.title("🎮 StudioOS")
sidebar_auth(orchestrator)
st.sidebar.caption("Records and coordinates work. Registered agents are definitions, not running AIs. "
                   "Signed-in identity is verified; names typed anywhere else carry no authority.")
signed_in = current_principal(orchestrator) is not None
nav = st.navigation({
    "Studio": [
        _page(overview, "Studio Overview", "overview", default=True),
        _page(projects, "Projects", "projects"),
        _page(agents, "AI Workforce", "agents"),
        _page(tasks, "Task Management", "tasks"),
        _page(workflows, "Workflow Management", "workflows"),
        _page(studio_control, "Scheduler and Studio Director", "studio_control"),
        _page(memory, "Studio Memory", "memory"),
        _page(production, "Production and Unity", "production"),
    ],
    "Governance and operations": [
        _page(approvals, "Governance and Approvals", "approvals"),
        _page(governance_overview, "Governance Overview", "governance_overview"),
        _page(budget, "Budget and Finance", "budget"),
        _page(security_access, "Security and Access", "security_access"),
        _page(system_health, "System Health", "system_health"),
        _page(reports_settings, "Reports and Settings", "reports_settings"),
    ],
}, expanded=True, position="sidebar" if signed_in else "hidden")  # 14 pages: do not hide any behind 'View more'
if not signed_in:
    # AUTHENTICATION GATE: no page is rendered for an unauthenticated visitor, whatever URL was requested. Pages and their
    # read models also enforce project visibility on their own (defence in depth), but nothing is shown here at all.
    st.title("🎮 StudioOS")
    st.info("Sign in with your operator name and passphrase (sidebar) to continue. Nothing is shown until you are signed in.")
    st.stop()
nav.run()
