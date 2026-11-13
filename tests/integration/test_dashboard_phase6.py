"""Phase 6 dashboard: the ten navigation pages, real (seeded) data, service-layer authorization from the UI, hostile text."""
import sqlite3
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from tests.integration.test_dashboard import APP, SRC, db, make  # noqa: E402
from tests.security.test_html_injection import PAYLOADS, assert_inert  # noqa: E402
from tests.unit.test_unity_phase7 import make_unity  # noqa: E402

NAV_TITLES = ["Studio Overview", "Projects", "AI Workforce", "Task Management", "Workflow Management",
              "Scheduler and Studio Director", "Governance and Approvals", "Budget and Finance", "Studio Memory", "Production and Unity",
              "Reports and Settings"]
NAV_PAGES = ["overview", "projects", "agents", "tasks", "workflows", "studio_control", "approvals", "budget", "memory",
             "production", "reports_settings"]

SEED_PRODUCTION = '''
from pathlib import Path
from tests.unit.test_unity_phase7 import make_unity
P = {payloads!r}
proj = o.tasks.create_project("Seeded RPG")
o.projects.update_profile(proj.id, o.people.owner, genre=P[0], description=P[1])
o.projects.add_milestone(proj.id, "ms " + P[2], o.people.owner)
unity = make_unity(Path(o.settings.unity_roots[0]))
o.unity_registry.register(proj.id, str(unity), o.people.owner)
o.unity_registry.inspect(proj.id, o.people.owner)
for i, bad in enumerate(P):
    o.unity_registry.add_asset(proj.id, "asset-%d %s" % (i, bad), "texture " + bad, o.people.operator)
    d = o.deliverables.create(proj.id, "game_design_document", "doc-%d %s" % (i, bad), o.agent_principal("game_designer"),
                              content=bad)
    if i % 2:
        o.deliverables.submit(d.id, o.people.owner)        # not the operator: the submitter may not approve their own deliverable
o.releases.create(proj.id, "1.0.0", o.people.owner)
o.recovery.checkpoint(proj.id, "cp " + P[3])
'''.replace("{payloads!r}", repr(PAYLOADS))


def test_navigation_declares_all_ten_pages_and_each_view_exists():
    src = (SRC / "studioos" / "dashboard" / "app.py").read_text(encoding="utf-8")
    for title in NAV_TITLES:
        assert f'"{title}"' in src, title
    for page in NAV_PAGES:
        assert (SRC / "studioos" / "dashboard" / "views" / f"{page}.py").is_file()


@pytest.mark.parametrize("page", NAV_PAGES)
def test_each_page_renders_empty_seeded_and_read_only(tmp_path, page):
    assert not make(tmp_path, page).run().exception
    d = tmp_path / "seeded"
    d.mkdir()
    assert not make(d, page, seed=SEED_PRODUCTION).run().exception, page
    v = tmp_path / "viewer"
    v.mkdir()
    assert not make(v, page, actor="viewer", seed=SEED_PRODUCTION).run().exception, page


@pytest.mark.parametrize("page", ["production", "reports_settings", "overview", "projects", "agents"])
def test_hostile_text_is_inert_on_the_new_pages(tmp_path, page):
    assert_inert(make(tmp_path, page, seed=SEED_PRODUCTION).run(), page)


def test_overview_shows_real_numbers_not_placeholders(tmp_path):
    at = make(tmp_path, "overview", seed=SEED_PRODUCTION).run()
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Active projects"] == "1" and metrics["Total tasks"] == "0" and metrics["Pending approvals"] == "0"
    assert metrics["Budget utilization"] == "n/a"          # no approved budget: honest n/a, not 0% or invented
    assert at.header[0].value == "StudioOS Studio"          # the configured studio name, not hardcoded in the page


def test_register_unity_project_from_the_ui_uses_the_service_and_is_confined(tmp_path):
    seed = 'o.tasks.create_project("UI game")'
    root = tmp_path / "allowed"
    root.mkdir(exist_ok=True)
    good = make_unity(root)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    outside = make_unity(elsewhere, "Out")
    at = make(tmp_path, "production", actor="operator", seed=seed).run()
    at.text_input(key="pr_path").input(str(outside)).run()
    at.button(key="pr_register").click().run()
    assert any("outside the allowed" in e.value for e in at.error)       # refused by the service, shown as an error
    c = db(tmp_path)
    assert c.execute("SELECT COUNT(*) FROM unity_projects").fetchone()[0] == 0
    c.close()
    at.text_input(key="pr_path").input(str(good)).run()
    at.button(key="pr_register").click().run()
    c = db(tmp_path)
    row = c.execute("SELECT owner FROM unity_projects").fetchone()
    assert row[0] == "Oscar Operator"
    assert c.execute("SELECT actor_verified FROM audit_log WHERE action='unity.registered'").fetchone()[0] == 1
    c.close()


def test_viewer_gets_no_action_buttons_on_production(tmp_path):
    at = make(tmp_path, "production", actor="viewer", seed=SEED_PRODUCTION).run()
    assert not at.exception
    keys = {b.key for b in at.button}
    assert not keys & {"pr_register", "pr_inspect", "as_add", "dl_create", "rl_create", "ru_build"}


def test_review_buttons_enforce_service_authorization(tmp_path):
    """The UI offers approve to an operator (role has review_tasks); a viewer never sees it. Approve changes state."""
    at = make(tmp_path, "production", actor="operator", seed=SEED_PRODUCTION).run()
    sel = at.selectbox(key="dl_sel")
    in_review = [o for o in sel.options if "[in_review]" in o]
    assert in_review
    sel.select(in_review[0]).run()
    at.button(key="dl_approved").click().run()
    c = db(tmp_path)
    assert c.execute("SELECT COUNT(*) FROM deliverables WHERE status='approved'").fetchone()[0] == 1
    assert c.execute("SELECT reviewer FROM deliverable_reviews WHERE decision='approved'").fetchone()[0] == "Oscar Operator"
    c.close()


def test_the_real_app_starts_and_shows_the_sign_in_sidebar(tmp_path, monkeypatch):
    for k, v in {"STUDIOOS_DB_PATH": tmp_path / "app.db", "STUDIOOS_LOG_DIR": tmp_path / "logs",
                 "STUDIOOS_BACKUP_DIR": tmp_path / "bk", "STUDIOOS_REPORTS_DIR": tmp_path / "rep"}.items():
        monkeypatch.setenv(k, str(v))
    import streamlit as st
    st.cache_resource.clear()          # get_orchestrator is process-global; another test may have cached its own DB
    at = AppTest.from_file(str(APP), default_timeout=90).run()
    assert not at.exception
    assert any("No operators exist" in w.value for w in at.sidebar.warning)
