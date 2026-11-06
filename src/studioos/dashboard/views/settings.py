import streamlit as st

from ...core.database import backup_database
from ...core.health import all_ok, run_health_checks
from ...core.migrations import current_version, latest_version
from ..components.ui import need_actor, run_action, table


def render(o) -> None:
    st.header("Settings")
    st.subheader("Configuration (secrets are never shown)")
    table([{"setting": k, "value": v} for k, v in o.settings.public_dict().items()])
    st.caption("Change configuration through environment variables or .env (see .env.example) and restart.")

    st.subheader("Health")
    checks = run_health_checks(o.settings, o.conn)
    table([{"check": c.name, "ok": "OK" if c.ok else "FAIL", "detail": c.detail} for c in checks])
    (st.success if all_ok(checks) else st.error)("All checks passed" if all_ok(checks) else "Some checks failed")
    st.caption(f"Database schema version {current_version(o.conn)} (latest {latest_version()})")

    st.subheader("AI providers")
    table(o.providers.list())
    st.caption("External API execution stays disabled until credentials and written authorization exist.")

    actor = need_actor(o)
    if not actor:
        return
    st.subheader("Operations")
    c1, c2, c3 = st.columns(3)
    with c1:
        if st.button("Create database backup", key="st_backup"):
            run_action(lambda: st.write(str(backup_database(o.conn, o.settings.backup_dir))), "Backup created")
    with c2:
        level = st.selectbox("Log level", ["DEBUG", "INFO", "WARNING", "ERROR"], index=1, key="st_level")
        if st.button("Apply log level", key="st_level_apply"):
            run_action(lambda: o.set_log_level(level, actor), "Log level changed (audited)")
    with c3:
        st.caption("Demo data creates a clearly labelled planning-only project. No work is executed.")
        if st.button("Load demo data", key="st_demo"):
            if run_action(lambda: o.seed_demo(actor), "Demo project ready"):
                st.rerun()
