"""Phase 9: generated documentation cannot drift from the code."""
from pathlib import Path

from studioos.governance.policy_manager import project_actions_markdown
from studioos.governance.project_access import permission_matrix_markdown

DOC = Path(__file__).resolve().parents[2] / "docs" / "PROJECT_PERMISSION_MATRIX.md"


def block(text: str, name: str) -> str:
    return text.split(f"<!-- {name}:start -->\n", 1)[1].split(f"\n<!-- {name}:end -->", 1)[0]


def test_permission_matrix_document_matches_the_code():
    text = DOC.read_text(encoding="utf-8")
    assert block(text, "matrix") == permission_matrix_markdown()
    assert block(text, "actions") == project_actions_markdown()


def test_the_other_phase_9_documents_exist_and_are_linked():
    docs = DOC.parent
    for name in ("SECURITY_MODEL.md", "OPERATIONAL_RUNBOOK.md", "PHASE_9_INITIAL_AUDIT.md", "PROJECT_PERMISSION_MATRIX.md"):
        assert (docs / name).is_file(), name
    assert "PROJECT_PERMISSION_MATRIX.md" in (docs / "SECURITY_MODEL.md").read_text(encoding="utf-8")
