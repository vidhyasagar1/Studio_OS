import streamlit as st

from ...core.health import all_ok, run_health_checks
from ...core.migrations import current_version, latest_version
from ..components.ui import reads, page_header, need_actor, project_picker, run_action, table
from . import _backups, _deletion


def render(o) -> None:
    page_header("Settings")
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
    _provider_wizard(o, actor)
    _backups.render(o, actor)
    st.subheader("Operations")
    c1, c2, c3 = st.columns(3)
    with c1:
        if st.button("Create database backup", key="st_backup"):
            run_action(lambda: st.write(o.backups.create(actor)["backup_id"]), "Encrypted backup created and verified")
    with c2:
        level = st.selectbox("Log level", ["DEBUG", "INFO", "WARNING", "ERROR"], index=1, key="st_level")
        if st.button("Apply log level", key="st_level_apply"):
            run_action(lambda: o.set_log_level(level, actor), "Log level changed (audited)")
    with c3:
        st.caption("Demo data creates a clearly labelled planning-only project. No work is executed.")
        if st.button("Load demo data", key="st_demo"):
            if run_action(lambda: o.seed_demo(actor), "Demo project ready"):
                st.rerun()
    _deletion.reset_controls(o, actor)


def _provider_wizard(o, actor) -> None:
    """Guided setup for a real AI provider. Keys are NEVER typed here: they live in the environment / untracked .env. Nothing is
    sent anywhere by this panel; it only shows the checklist and files the governed requests."""
    st.subheader("AI provider setup")
    if not st.checkbox("Show the provider setup wizard", key="pw_show"):       # nothing below is built until asked for
        st.caption("Real AI providers are disabled by default. Tick the box to configure one (nothing is sent anywhere by this panel).")
        return
    st.caption("Disabled by default. Order: 1) configure in .env  2) grant to a project  3) request activation  4) an owner decides "
               "both approvals  5) an owner activates (limited calls and time)  6) switch off any time. Costs are paid by the key's "
               "owner; StudioOS records usage but never pays.")
    name = st.selectbox("Provider", ["anthropic", "openai", "local_model"], key="pw_provider")
    prov = o.providers.get(name)
    st.text(f"Status: {prov.status().value} - {prov.status_reason()}")
    envs = {"anthropic": "STUDIOOS_EXTERNAL_API_ENABLED=true and STUDIOOS_ANTHROPIC_API_KEY=<your key> (and STUDIOOS_DEFAULT_MODEL)",
            "openai": "STUDIOOS_EXTERNAL_API_ENABLED=true and STUDIOOS_OPENAI_API_KEY=<your key> (and STUDIOOS_DEFAULT_MODEL)",
            "local_model": "STUDIOOS_LOCAL_MODEL_ENDPOINT=http://127.0.0.1:<port> (loopback only) and STUDIOOS_DEFAULT_MODEL"}
    st.text("Step 1 - configuration (edit .env, then restart): " + envs[name])
    if name == "local_model":
        st.info("The local model stays on this machine, needs no key and no activation once its endpoint is configured.")
        return
    project = project_picker(o, "pw_proj")
    if project is None:
        return
    readiness = reads(o).provider_readiness(name, project.id)
    table([{"check": c["check"], "ok": "OK" if c["ok"] else "missing", "detail": c["detail"]} for c in readiness["checks"]])
    live = reads(o).active_activation(project.id, name)
    if live:
        st.success(f"Active: {live['calls_used']}/{live['max_calls']} calls used, expires {live['expires_at']}")
        reason = st.text_input("Reason for switching off", key="pw_revoke_reason")
        if st.button("Switch off now", key="pw_revoke"):
            run_action(lambda: o.provider_activation.revoke_activation(live["id"], actor, reason), "Activation revoked (audited)")
        return
    c1, c2 = st.columns(2)
    with c1:
        why = st.text_input("Step 2/3 - reason for this project", key="pw_reason")
        if st.button("Grant to project", key="pw_grant"):
            run_action(lambda: o.provider_activation.grant_project_permission(name, project.id, actor, why), "Granted to the project")
        if st.button("Request activation approvals", key="pw_request"):
            run_action(lambda: st.write(o.provider_activation.request_activation(name, project.id, actor, why)),
                       "Two approvals filed; decide them in the Approval Center (Step 4)")
    with c2:
        a = st.number_input("Activation approval id", min_value=1, step=1, key="pw_a")
        b = st.number_input("Data-transfer approval id", min_value=1, step=1, key="pw_b")
        calls = st.number_input("Maximum calls", min_value=1, max_value=1000, value=20, step=1, key="pw_calls")
        hours = st.number_input("Valid for (hours)", min_value=0.25, max_value=24.0, value=4.0, step=0.25, key="pw_hours")
        if st.button("Activate (owner only)", key="pw_activate"):
            if run_action(lambda: o.provider_activation.activate(name, project.id, actor, int(a), int(b), int(calls), float(hours)),
                          "Activated: both approvals consumed"):
                st.rerun()
