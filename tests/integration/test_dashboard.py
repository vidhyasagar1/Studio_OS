"""Dashboard smoke + interaction tests using Streamlit's headless AppTest (no browser)."""
import textwrap
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from tests.conftest import PASSPHRASE  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
APP = SRC / "studioos" / "dashboard" / "app.py"
PAGES = ["overview", "agents", "projects", "tasks", "workflows", "approvals", "budget", "memory",
         "quality", "settings", "production", "reports_settings", "studio_control", "security_access", "governance_overview",
         "system_health"]

# The orchestrator is built ONCE per database (cache_resource) so the signing key and signed-in
# principal survive Streamlit reruns, exactly like the real app.
SCRIPT = '''
import sys
sys.path.insert(0, r"{src}")
import streamlit as st
from studioos.core.config import Settings
from studioos.core.database import init_db
from studioos.studio.orchestrator import StudioOrchestrator
from studioos.dashboard.views import {page}


@st.cache_resource
def build(db):
    s = Settings(db_path=db, agents_dir=r"{agents}", reports_dir=r"{rep}", backup_dir=r"{bk}", log_dir=r"{logs}",
                 unity_roots=[r"{allowed}"], import_roots=[r"{allowed}"], evidence_roots=[r"{allowed}"])
    o = StudioOrchestrator(init_db(db), s)
    o.bootstrap()
    from tests.conftest import make_people
    o.people = make_people(o.identity)
    {seed}
    return o


o = build(r"{db}")
if "{actor}" and "principal" not in st.session_state:
    st.session_state["principal"] = getattr(o.people, "{actor}")
{page}.render(o)
'''


def make(tmp_path, page, actor="owner", seed="pass"):
    (tmp_path / "allowed").mkdir(exist_ok=True)
    seed = textwrap.indent(seed.strip(), "    ")[4:]          # template places the first line itself
    code = SCRIPT.format(src=SRC, page=page, actor=actor, db=tmp_path / "d.db", agents=REPO / "agents",
                         rep=tmp_path / "rep", bk=tmp_path / "bk", logs=tmp_path / "logs",
                         allowed=tmp_path / "allowed", seed=seed)
    return AppTest.from_string(code, default_timeout=90)


def db(tmp_path):
    from studioos.core.database import connect
    return connect(tmp_path / "d.db")


@pytest.mark.parametrize("page", PAGES)
def test_every_page_renders_on_empty_database(tmp_path, page):
    at = make(tmp_path, page).run()
    assert not at.exception, f"{page}: {at.exception}"


@pytest.mark.parametrize("page", PAGES)
def test_every_page_renders_with_demo_data_signed_out(tmp_path, page):
    at = make(tmp_path, page, actor="", seed="o.seed_demo(o.people.owner)").run()
    assert not at.exception, f"{page}: {at.exception}"


@pytest.mark.parametrize("page", ["tasks", "workflows", "budget"])
def test_demo_data_is_labelled(tmp_path, page):
    at = make(tmp_path, page, seed="o.seed_demo(o.people.owner)").run()
    assert not at.exception
    assert any("DEMO DATA" in w.value for w in at.warning), f"{page} lacks demo label"


def test_changes_are_disabled_when_signed_out_or_read_only(tmp_path):
    out = make(tmp_path, "settings", actor="").run()
    assert any("Sign in" in w.value for w in out.warning)
    assert not [b for b in out.button if b.key == "st_demo"]
    viewer = make(tmp_path, "settings", actor="viewer").run()
    assert any("read-only" in i.value for i in viewer.info)
    assert not [b for b in viewer.button if b.key == "st_demo"]


def test_load_demo_data_button_creates_labelled_project(tmp_path):
    at = make(tmp_path, "settings", actor="operator").run()
    at.button(key="st_demo").click().run()
    assert not at.exception          # the page reruns after success, so verify the persisted state
    c = db(tmp_path)
    assert c.execute("SELECT COUNT(*) FROM projects WHERE is_demo=1").fetchone()[0] == 1
    assert c.execute("SELECT actor, actor_verified FROM audit_log WHERE action='project.created'"
                     ).fetchone()[:] == ("Oscar Operator", 1)
    c.close()
    at2 = make(tmp_path, "projects", actor="operator").run()                       # the operator who loaded it still sees it, labelled
    assert not at2.exception and any("DEMO DATA" in w.value for w in at2.warning)
    at3 = make(tmp_path, "projects").run()                                         # demo data is members-only: signed-out sees nothing
    assert not at3.exception and not any("DEMO DATA" in w.value for w in at3.warning)


def test_empty_overview_shows_zero_not_fabricated_activity(tmp_path):
    at = make(tmp_path, "overview").run()
    vals = {m.label: m.value for m in at.metric}
    assert vals["Active projects"] == "0" and vals["Pending approvals"] == "0" and vals["Total tasks"] == "0"
    assert vals["Completed"] == "0" and vals["Blocked"] == "0" and vals["Budget utilization"] == "n/a"
    assert "No projects yet. Create one on the Projects page." in [c.value for c in at.caption]


def test_agents_page_lists_all_14(tmp_path):
    at = make(tmp_path, "agents").run()
    assert not at.exception
    assert len(at.dataframe[0].value) == 14


SEED_APPROVAL = ('from studioos.core.models import ActionCategory\n'
                 'o.approvals.request(ActionCategory.DESTRUCTIVE_OP, "asset pack", "agent:marketing_agent")')


def test_only_an_authorized_signed_in_human_can_approve_via_dashboard(tmp_path):
    # An operator is a real, signed-in human WITHOUT approval authority: refused, still pending.
    at = make(tmp_path, "approvals", actor="operator", seed=SEED_APPROVAL).run()
    at.button(key="ap_ok_1").click().run()
    assert any("lacks permission" in e.value for e in at.error)
    c = db(tmp_path)
    assert c.execute("SELECT status FROM approvals WHERE id=1").fetchone()[0] == "pending"
    c.close()
    ok = make(tmp_path, "approvals", actor="approver", seed=SEED_APPROVAL).run()
    ok.button(key="ap_ok_1").click().run()
    assert not ok.exception
    c = db(tmp_path)
    assert tuple(c.execute("SELECT status, decided_by FROM approvals WHERE id=1").fetchone()) == (
        "approved", "Alice Approver")
    c.close()


def test_full_app_sign_in_flow(tmp_path, monkeypatch):
    from studioos.core.database import init_db
    from studioos.core.identity import IdentityService
    monkeypatch.setenv("STUDIOOS_DB_PATH", str(tmp_path / "app.db"))
    monkeypatch.setenv("STUDIOOS_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("STUDIOOS_BACKUP_DIR", str(tmp_path / "bk"))
    at = AppTest.from_file(str(APP), default_timeout=90).run()
    assert not at.exception, at.exception
    assert any("No operators exist yet" in w.value for w in at.sidebar.warning)
    assert not any("StudioOS Studio" in h.value for h in at.header)  # nothing of the overview before sign-in
    assert any("Nothing is shown until you are signed in" in i.value for i in at.info)   # only the authentication gate
    c = init_db(tmp_path / "app.db")
    IdentityService(c).create_operator("Vidhya", "owner", PASSPHRASE)
    c.close()
    at = AppTest.from_file(str(APP), default_timeout=90).run()
    assert not at.sidebar.warning
    at.sidebar.text_input(key="signin_name").set_value("Vidhya")
    at.sidebar.text_input(key="signin_secret").set_value("wrong wrong wrong")
    at.sidebar.button[0].click().run()
    assert any("invalid operator name or passphrase" in e.value for e in at.sidebar.error)
    at.sidebar.text_input(key="signin_secret").set_value(PASSPHRASE)
    at.sidebar.button[0].click().run()
    assert not at.exception
    assert any("Signed in: Vidhya" in s.value for s in at.sidebar.success)
    assert any("StudioOS Studio" in h.value for h in at.header)      # overview header = configured studio name, after sign-in


def test_the_provider_wizard_shows_status_never_a_secret_and_files_governed_requests_only(tmp_path):
    seed = "o.projects.create_project('Wizard game', '', o.people.operator)"
    at = make(tmp_path, "settings", actor="operator", seed=seed).run()
    assert not at.exception
    assert any("AI provider setup" in s.value for s in at.subheader)
    at.checkbox(key="pw_show").check().run()
    assert not at.exception
    text = " ".join(t.value for t in at.text)
    assert "STUDIOOS_ANTHROPIC_API_KEY=<your key>" in text and "DISABLED" in text           # instructions, never a value
    assert not at.text_input(key="pw_reason").value
    at.text_input(key="pw_reason").set_value("<script>alert(1)</script> drafting help").run()
    at.button(key="pw_request").click().run()
    assert not at.exception
    c = db(tmp_path)
    assert c.execute("SELECT COUNT(*) FROM approvals WHERE category IN ('external_api_activation','external_data_transfer')"
                     ).fetchone()[0] == 2
    assert c.execute("SELECT COUNT(*) FROM provider_activations").fetchone()[0] == 0           # nothing is active until an owner does it
    c.close()
    at.selectbox(key="pw_provider").select("local_model").run()
    assert not at.exception and any("stays on this machine" in i.value for i in at.info)
