"""Task state machine and field validation."""
from __future__ import annotations

from datetime import date, datetime
from typing import Iterable, Optional

from ..core.exceptions import ValidationFailed
from ..core.models import TaskStatus as S

ALLOWED: dict[S, set[S]] = {
    S.DRAFT: {S.PENDING, S.CANCELLED},
    S.PENDING: {S.READY, S.BLOCKED, S.CANCELLED},
    S.BLOCKED: {S.PENDING, S.READY, S.CANCELLED},
    S.READY: {S.ASSIGNED, S.BLOCKED, S.CANCELLED},
    S.ASSIGNED: {S.IN_PROGRESS, S.READY, S.BLOCKED, S.CANCELLED},
    S.IN_PROGRESS: {S.REVIEW, S.FAILED, S.BLOCKED, S.CANCELLED},
    S.REVIEW: {S.COMPLETED, S.REVISION_REQUIRED, S.FAILED, S.CANCELLED},
    S.REVISION_REQUIRED: {S.IN_PROGRESS, S.CANCELLED},
    S.FAILED: {S.PENDING, S.CANCELLED},       # PENDING == retry
    S.COMPLETED: set(),
    S.CANCELLED: set(),
}

MAX_TITLE = 200
MAX_TEXT = 20_000


def can_transition(old: S, new: S) -> bool:
    return new in ALLOWED[old]


def normalize_due_date(value: Optional[str]) -> Optional[str]:
    """Accept YYYY-MM-DD or ISO datetime; return normalized string or None."""
    if value in (None, ""):
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        return datetime.fromisoformat(value).isoformat(timespec="seconds")
    except (TypeError, ValueError):
        raise ValidationFailed(f"invalid due date '{value}' (use YYYY-MM-DD or ISO datetime)") from None


def clean_list(items: Optional[Iterable[str]], what: str) -> list[str]:
    out = []
    for i in items or []:
        if not isinstance(i, str):
            raise ValidationFailed(f"{what} entries must be strings")
        i = i.strip()
        if i:
            if len(i) > 1000:
                raise ValidationFailed(f"{what} entry too long")
            out.append(i)
    return out


def validate_text_fields(title: str, description: str) -> None:
    if not title or not title.strip():
        raise ValidationFailed("task title is required")
    if len(title) > MAX_TITLE:
        raise ValidationFailed(f"title longer than {MAX_TITLE} characters")
    if len(description) > MAX_TEXT:
        raise ValidationFailed("description too long")


def validate_for_submission(title: str, acceptance_criteria: list[str]) -> None:
    validate_text_fields(title, "")
    if not acceptance_criteria:
        raise ValidationFailed("a task needs at least one acceptance criterion before submission")
