"""System Health: database, migrations, agents, workflows, executions, Unity status, backups, audit chain.
Read-only; needs a signed-in human. No credential, key or secret value is ever shown (booleans and file names only)."""
import streamlit as st

from ..components.ui import current_principal, md_escape, table


def render(o) -> None:
    st.header("System Health")
    principal = current_principal(o)
    if principal is None:
        st.info("Sign in (sidebar) to see system health.")
        return
    h = o.security.system_health(principal)
    bad = [c for c in h["checks"] if not c["ok"]]
    (st.success if not bad else st.error)("All health checks pass." if not bad else f"{len(bad)} health check(s) failing.")
    tabs = st.tabs(["Checks", "Migrations", "Agents, workflows, executions", "Unity", "Backups", "Audit chain"])
    with tabs[0]:
        table([{"check": c["name"], "ok": "OK" if c["ok"] else "FAIL", "detail": md_escape(c["detail"], 160)} for c in h["checks"]])
    with tabs[1]:
        s = h["schema"]
        st.metric("Schema version", f"{s['current']} / {s['latest']}")
        table([{"applied migration": v} for v in s["applied"]])
    with tabs[2]:
        st.markdown("**Agents** by lifecycle state / health")
        table([{"state": k, "count": v} for k, v in h["agents"]["by_state"].items()])
        table([{"health": k, "count": v} for k, v in h["agents"]["by_health"].items()])
        table(h["agents"]["attention"], "No agent needs attention.")
        st.markdown("**Workflow runs**")
        table([{"status": k, "count": v} for k, v in h["workflows"].items()], "No workflow runs.")
        st.markdown("**Executions**")
        table([{"status": k, "count": v} for k, v in h["executions"]["by_status"].items()], "No executions.")
        st.metric("Unfinished for over an hour", h["executions"]["stale_unfinished"])
    with tabs[3]:
        u = h["unity"]
        st.markdown(f"Unity execution enabled: **{u['execution_enabled']}** - editor configured: **{u['editor_configured']}**"
                    + (f" (`{md_escape(u['editor_file'], 60)}`)" if u["editor_file"] else ""))
        st.warning("Validated against a real Unity installation: **" + ("yes" if u["validated_with_real_unity"] else "no")
                   + "**. " + u["note"])
        table([{"project status": k, "count": v} for k, v in u["projects"].items()], "No Unity projects registered.")
        table([{"run status": k, "count": v} for k, v in u["runs"].items()], "No Unity runs recorded.")
    with tabs[4]:
        b = h["backups"]
        st.metric("Backups", b["count"])
        if b["newest"]:
            st.markdown(f"Newest: `{md_escape(b['newest']['name'], 80)}` - {b['newest']['bytes']} bytes - "
                        f"{b['newest']['age_hours']} h old - integrity: **{md_escape(b['integrity'], 60)}**")
        else:
            st.caption("No backups found. Create one under Reports and Settings.")
    with tabs[5]:
        c = h["audit_chain"]
        (st.success if c["ok"] else st.error)(
            "Audit chain verified." if c["ok"] else f"Audit chain BROKEN at row {c['first_break']}: {md_escape(c['reason'], 120)}")
        st.write({"rows": c["rows"], "hashed": c["hashed"], "legacy (pre-013)": c["legacy_unchained"],
                  "head": (c["head"][:16] + "...") if c["head"] else "none"})
