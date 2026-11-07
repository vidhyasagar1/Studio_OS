"""Authorization inventory generated from the code: every central policy key, its requirements and the source files that call it.

The result is embedded in docs/AUTHORIZATION_INVENTORY.md and tests/security/test_authorization_inventory.py fails if the document
drifts from the code or if a key has no enforcement point (other than the explicitly listed domain rules that are only reached
through another rule). Nothing here grants or checks permission; it only reads the tables."""
from __future__ import annotations

import re
from pathlib import Path

from .policy_manager import PROJECT_ACTIONS, STUDIO_ACTIONS, PolicyManager

# Deliberate placeholders: they always deny a feature that has no implementation ("an approval alone never enables a feature that
# does not exist"), so no service calls them by design.
PLACEHOLDER_RULES = {"external.activate_api", "external.communicate", "external.transfer_data"}
INDIRECT_RULES: set[str] = set()


def _sources(src_root: Path) -> dict[str, str]:
    out = {}
    for p in sorted(src_root.rglob("*.py")):
        if p.name in ("policy_manager.py", "inventory.py"):
            continue
        out[p.relative_to(src_root).as_posix()] = p.read_text(encoding="utf-8", errors="replace")
    return out


def _callers(sources: dict[str, str], pattern: str) -> list[str]:
    rx = re.compile(pattern)
    return [name for name, text in sources.items() if rx.search(text)]


def domain_rule_keys() -> list[str]:
    return sorted(f"{d}.{a}" for d, a in PolicyManager(approvals=None)._rules)


def inventory_rows(src_root: Path) -> list[dict]:
    sources = _sources(src_root)
    rows = []
    for key, s in PROJECT_ACTIONS.items():
        rows.append({"kind": "project action", "key": key,
                     "requires": f"project capability `{s.capability}`" + (f" + global `{s.human_perm.value}`" if s.human_perm else ""),
                     "principals": "human member" + (", agent on its own task" if s.agents else "") + ", system",
                     "callers": _callers(sources, rf"""["']{re.escape(key)}["']""")})
    for key, s in STUDIO_ACTIONS.items():
        comps = "none" if s.system_components is None else ("any component" if s.system_components == ("*",)
                                                             else "system:" + "/".join(s.system_components))
        rows.append({"kind": "studio action", "key": key,
                     "requires": f"global `{s.human_perm.value}`" if s.human_perm else "verified principal",
                     "principals": f"human; system: {comps}; agents: {'yes' if s.agents else 'never'}",
                     "callers": _callers(sources, rf"""["']{re.escape(key)}["']""")})
    for key in domain_rule_keys():
        domain, action = key.split(".", 1)
        patterns = [rf"""["']{re.escape(domain)}["']\s*,\s*["']{re.escape(action)}["']"""]     # enforce("domain", "action"
        if domain == "unity":
            patterns.append(rf"""_enforce\(\s*["']{re.escape(action)}["']""")                  # registry._enforce("action"
        if domain == "production":
            patterns.append(rf"""_gate\(\s*["']{re.escape(action)}["']""")                     # service._gate("capability"
        if key == "filesystem.read":
            patterns.append(r"""\.resolve_path\(""")                                           # the single path door
        callers = sorted({c for pat in patterns for c in _callers(sources, pat)})
        rows.append({"kind": "domain rule", "key": key, "requires": "rule-specific (see PolicyManager)",
                     "principals": "see rule", "callers": callers})
    return rows


def inventory_markdown(src_root: Path) -> str:
    lines = ["| Kind | Key | Requires | Principals | Enforced in (service files) |", "|---|---|---|---|---|"]
    for r in inventory_rows(src_root):
        where = ", ".join(f"`{c}`" for c in r["callers"]) or ("placeholder: always denies an unimplemented feature"
                                                              if r["key"] in PLACEHOLDER_RULES else "**NO DIRECT CALLER**")
        lines.append(f"| {r['kind']} | `{r['key']}` | {r['requires']} | {r['principals']} | {where} |")
    return chr(10).join(lines)
