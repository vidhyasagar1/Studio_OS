"""Output validation for agent executions. Rule-based and deterministic; it never judges quality or truth."""
from __future__ import annotations

from typing import Any

from ..core.database import utcnow_iso
from ..core.logging_config import redact_secrets

MAX_OUTPUT_CHARS = 200_000


def validate_output(text: str, max_chars: int = MAX_OUTPUT_CHARS) -> dict[str, Any]:
    """Structural checks only: non-empty, bounded, and free of credential-looking strings.
    `valid=True` means 'passed these checks', NOT 'correct' - correctness needs human verification."""
    issues: list[str] = []
    if not text or not text.strip():
        issues.append("output is empty")
    if len(text or "") > max_chars:
        issues.append(f"output exceeds {max_chars} characters")
    if text and redact_secrets(text) != text:
        issues.append("output appears to contain a secret or credential")
    return {"valid": not issues, "issues": issues, "checked_at": utcnow_iso(),
            "rules": ["non_empty", "max_length", "no_secrets"]}
