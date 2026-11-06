"""WP2: the authorization inventory cannot drift from the code, and every central key has an enforcement point."""
from pathlib import Path

from studioos.governance.inventory import PLACEHOLDER_RULES, inventory_markdown, inventory_rows
from studioos.governance.policy_manager import PROJECT_ACTIONS, STUDIO_ACTIONS

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "AUTHORIZATION_INVENTORY.md"


def test_every_central_key_has_an_enforcement_point_or_is_a_declared_placeholder():
    rows = inventory_rows(ROOT / "src" / "studioos")
    assert len(rows) == len(PROJECT_ACTIONS) + len(STUDIO_ACTIONS) + len([r for r in rows if r["kind"] == "domain rule"])
    unenforced = [r["key"] for r in rows if not r["callers"] and r["key"] not in PLACEHOLDER_RULES]
    assert unenforced == [], f"keys with no enforcement point: {unenforced}"
    for r in rows:                                   # placeholders must really have no caller (otherwise they are not placeholders)
        if r["key"] in PLACEHOLDER_RULES:
            assert r["callers"] == [], r


def test_the_inventory_document_matches_the_code():
    text = DOC.read_text(encoding="utf-8")
    block = text.split("<!-- inventory:start -->\n", 1)[1].split("\n<!-- inventory:end -->", 1)[0]
    assert block == inventory_markdown(ROOT / "src" / "studioos")
