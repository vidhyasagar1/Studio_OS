"""StudioOS command-line entry point.

    python -m studioos.studio.main <command> [arg] [--role ROLE]

    init | health | backup | backup-list | backup-verify <id> | restore <id> --yes [--replace-live] | backup-prune [--keep N] | dashboard-start|dashboard-stop|dashboard-status [--port N] | status | agents | workflows | report | unity-check <path>
    operators                      list operators
    operator-add <name> [--role]   first operator becomes 'owner' (local bootstrap); later ones need an owner
    seed-demo                      create the labelled demo project (needs a signed-in operator)

Authentication for commands that change governed state: operator name from STUDIOOS_OPERATOR (or a prompt)
and passphrase from a hidden prompt (or STUDIOOS_OPERATOR_PASSPHRASE for automation - avoid storing it in files).
Exit codes: 0 success, 1 failure/unhealthy/denied, 2 usage error.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from typing import Optional, Sequence

from ..core.config import load_settings
from ..core.database import init_db
from ..core.health import all_ok, run_health_checks
from ..core.identity import ROLES
from ..core.logging_config import setup_logging


def _orch(settings):
    from .orchestrator import StudioOrchestrator
    return StudioOrchestrator.from_settings(settings)


def _sign_in(o):
    name = os.environ.get("STUDIOOS_OPERATOR") or input("operator name: ").strip()
    passphrase = os.environ.get("STUDIOOS_OPERATOR_PASSPHRASE") or getpass.getpass("passphrase: ")
    return o.identity.authenticate(name, passphrase)


def cmd_init(settings, _args) -> int:
    init_db(settings.db_path).close()
    print(f"database ready: {settings.db_path}")
    return 0


def cmd_health(settings, _args) -> int:
    conn = init_db(settings.db_path)
    try:
        checks = run_health_checks(settings, conn)
    finally:
        conn.close()
    for c in checks:
        print(f"[{'OK' if c.ok else 'FAIL'}] {c.name}: {c.detail}")
    return 0 if all_ok(checks) else 1


def _with_backups(settings, fn) -> int:
    o = _orch(settings)
    try:
        who = _sign_in(o)
        return fn(o, who)
    finally:
        try:
            o.close()
        except Exception:
            pass


def cmd_backup(settings, _args) -> int:
    """Encrypted, verified backup (needs an operator sign-in). Nothing is ever written unencrypted."""
    def run(o, who):
        m = o.backups.create(who)
        print(f"backup written: {m['backup_id']} (schema {m['schema_version']}, {m['payload_bytes']} bytes, {m['provider']})")
        return 0
    return _with_backups(settings, run)


def cmd_backup_list(settings, _args) -> int:
    def run(o, who):
        for r in o.backups.list(who):
            print(f"{r['backup_id']}  {r.get('created_at', '-')}  {r.get('kind', '-')}  schema {r.get('schema_version', '-')}  {r['status']}")
        return 0
    return _with_backups(settings, run)


def cmd_backup_verify(settings, args) -> int:
    if not args.arg:
        print("usage: backup-verify <backup id>", file=sys.stderr)
        return 2

    def run(o, who):
        r = o.backups.verify(args.arg, who)
        print(f"OK: {r['backup_id']} schema {r['schema_version']}, restorable={r['restorable']}, needs_migration={r['needs_migration']}")
        return 0
    return _with_backups(settings, run)


def cmd_restore(settings, args) -> int:
    """restore <backup id> --yes [--replace-live]. Default: write a new validated database under <backup dir>/restored/."""
    if not args.arg:
        print("usage: restore <backup id> --yes [--replace-live]", file=sys.stderr)
        return 2
    if not args.yes:
        print("restoring needs explicit confirmation: add --yes (and --replace-live only with every other StudioOS process stopped)",
              file=sys.stderr)
        return 2

    def run(o, who):
        r = o.backups.restore(args.arg, who, confirm=True, replace_live=bool(args.replace_live))
        print(f"restored to: {r['restored_to']} (schema {r['schema_version']}, needs_migration={r['needs_migration']})")
        if r["pre_restore_backup"]:
            print(f"the previous database was backed up first as {r['pre_restore_backup']}")
        return 0
    return _with_backups(settings, run)


def cmd_backup_prune(settings, args) -> int:
    def run(o, who):
        r = o.backups.apply_retention(who, int(args.keep or 10))
        print(f"kept {len(r['kept'])}, removed {len(r['removed'])}")
        return 0
    return _with_backups(settings, run)


def cmd_status(settings, _args) -> int:
    o = _orch(settings)
    try:
        print(json.dumps(o.reports.studio_report(o.identity.issue_system("cli")), indent=2))
    finally:
        o.close()
    return 0


def cmd_agents(settings, _args) -> int:
    o = _orch(settings)
    try:
        for a in o.agents.list():
            print(f"{a.id:22} {a.department:12} v{a.version} {a.status.value:8} {a.name}")
    finally:
        o.close()
    return 0


def cmd_workflows(settings, _args) -> int:
    o = _orch(settings)
    try:
        for w in o.workflow_registry.list():
            print(f"{w.id} v{w.version}: {len(w.stages)} stages - {w.name}")
    finally:
        o.close()
    return 0


def cmd_report(settings, _args) -> int:
    o = _orch(settings)
    try:
        md = o.reports.to_markdown("Studio report", o.reports.studio_report(o.identity.issue_system("cli")))
        print(md)
        print(f"saved: {o.reports.save('studio_report', md, settings.reports_dir)}")
    finally:
        o.close()
    return 0


def cmd_operators(settings, _args) -> int:
    o = _orch(settings)
    try:
        ops = o.identity.list_operators()
        if not ops:
            print("no operators configured; create the first owner with: operator-add <name>")
        for op in ops:
            print(f"{op.name:24} {op.role:9} {'active' if op.active else 'inactive'}  last_login={op.last_login}")
    finally:
        o.close()
    return 0


def cmd_operator_add(settings, args) -> int:
    if not args.arg:
        print("usage: operator-add <name> [--role owner|approver|operator|viewer]", file=sys.stderr)
        return 2
    o = _orch(settings)
    try:
        first = o.identity.operator_count() == 0
        role = args.role or ("owner" if first else "operator")
        if role not in ROLES:
            print(f"role must be one of {ROLES}", file=sys.stderr)
            return 2
        creator = None if first else _sign_in(o)
        passphrase = os.environ.get("STUDIOOS_NEW_OPERATOR_PASSPHRASE")
        if not passphrase:
            passphrase = getpass.getpass("new operator passphrase (min 12 chars): ")
            if getpass.getpass("repeat passphrase: ") != passphrase:
                print("passphrases do not match", file=sys.stderr)
                return 1
        op = o.identity.create_operator(args.arg, role, passphrase, creator)
        print(f"operator '{op.name}' created with role '{op.role}'")
    finally:
        o.close()
    return 0


def cmd_seed_demo(settings, _args) -> int:
    o = _orch(settings)
    try:
        p = o.seed_demo(_sign_in(o))
        print(f"demo project ready: #{p.id} {p.name}")
    finally:
        o.close()
    return 0


def cmd_unity_check(settings, args) -> int:
    path = args.arg or (str(settings.unity_project_path) if settings.unity_project_path else None)
    if not path:
        print("usage: unity-check <path> (or set STUDIOOS_UNITY_PROJECT_PATH)", file=sys.stderr)
        return 2
    o = _orch(settings)
    try:
        rep = o.unity_validate(path, _sign_in(o))          # signed-in operator; path must be inside the allowed Unity roots
    finally:
        o.close()
    print(f"{'VALID' if rep.valid else 'INVALID'}: {rep.path}")
    for i in rep.issues:
        print(f"  [{i.severity}] {i.message}")
    return 0 if rep.valid else 1


def _dashboard(settings, args):
    from .ops import DashboardProcess, DEFAULT_PORT
    return DashboardProcess(settings, int(args.port) if args.port else DEFAULT_PORT)


def cmd_dashboard_start(settings, args) -> int:
    r = _dashboard(settings, args).start()
    print(f"dashboard started: {r['url']} (pid {r['pid']}); log {r['log']}")
    return 0


def cmd_dashboard_stop(settings, args) -> int:
    r = _dashboard(settings, args).stop()
    print(f"dashboard stopped (pid {r['pid']})" if r["stopped"] else f"nothing stopped: {r['reason']}")
    return 0


def cmd_dashboard_status(settings, args) -> int:
    r = _dashboard(settings, args).status()
    print(json.dumps(r, indent=2))
    return 0 if r["running"] and r.get("healthy") else 1


COMMANDS = {"dashboard-start": cmd_dashboard_start, "dashboard-stop": cmd_dashboard_stop, "dashboard-status": cmd_dashboard_status,
            "init": cmd_init, "health": cmd_health, "backup": cmd_backup, "backup-list": cmd_backup_list, "backup-verify": cmd_backup_verify,
            "restore": cmd_restore, "backup-prune": cmd_backup_prune, "status": cmd_status,
            "agents": cmd_agents, "workflows": cmd_workflows, "report": cmd_report,
            "operators": cmd_operators, "operator-add": cmd_operator_add, "seed-demo": cmd_seed_demo,
            "unity-check": cmd_unity_check}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="studioos")
    parser.add_argument("command", choices=sorted(COMMANDS))
    parser.add_argument("arg", nargs="?", default=None)
    parser.add_argument("--role", default=None)
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--replace-live", action="store_true")
    parser.add_argument("--keep", default=None)
    parser.add_argument("--port", default=None)
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    settings = load_settings()
    setup_logging(settings.log_level, settings.log_dir)
    try:
        return COMMANDS[args.command](settings, args)
    except Exception as e:  # useful message, no stack dump (and no secrets) for operators
        print(f"ERROR: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
