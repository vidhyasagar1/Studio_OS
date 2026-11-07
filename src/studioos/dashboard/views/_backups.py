"""Encrypted backup management. Backups are encrypted with the Windows user's key (DPAPI), verified after creation, and restored only
to a NEW file by default. Replacing the live database is deliberately not offered here: it needs every StudioOS process stopped and
is done from the command line (`restore <id> --yes --replace-live`)."""
from __future__ import annotations

import streamlit as st

from ...core.exceptions import StudioOSError
from ..components.ui import current_principal, md_escape, run_action, table


def render(o, actor) -> None:
    st.subheader("Encrypted backups")
    st.caption("Encrypted with the key of the Windows user running StudioOS: they cannot be opened by another user or on another "
               "machine (see docs/BACKUP_RESTORE.md). The audit anchor key is not part of a backup.")
    principal = current_principal(o)
    if principal is None:
        st.info("Sign in to manage backups.")
        return
    try:
        rows = o.backups.list(principal)
    except StudioOSError as e:
        st.info(md_escape(e, 300))
        return
    table([{"id": r["backup_id"], "created": r.get("created_at", ""), "kind": r.get("kind", ""), "schema": r.get("schema_version", ""),
            "bytes": r.get("bytes", ""), "created by": r.get("created_by", ""), "status": r["status"]} for r in rows],
          "No backups yet.")
    if not actor:
        return
    if st.button("Create an encrypted backup now", key="bk_create"):
        run_action(lambda: o.backups.create(actor), "Backup created and verified")
    complete = [r["backup_id"] for r in rows if r.get("status") == "complete"]
    if not complete:
        return
    sel = st.selectbox("Backup", complete, key="bk_sel")
    c = st.columns(3)
    if c[0].button("Verify (decrypt and check)", key="bk_verify"):
        run_action(lambda: o.backups.verify(sel, actor), "Verified: decrypts, hashes match, integrity ok")
    confirm = c[1].checkbox("Yes, restore to a NEW file (the live database is not touched)", key="bk_confirm")
    if c[1].button("Restore to a new file", key="bk_restore"):
        run_action(lambda: st.write(o.backups.restore(sel, actor, confirm=bool(confirm))["restored_to"]), "Restored to a new file")
    keep = c[2].number_input("Keep the newest", min_value=1, max_value=1000, value=10, step=1, key="bk_keep")
    if c[2].button("Remove older backups (owner)", key="bk_prune"):
        run_action(lambda: st.write(o.backups.apply_retention(actor, int(keep))), "Retention applied")
