"""Steam integration foundation: a release-readiness checklist. Publishing is NOT implemented."""
from __future__ import annotations

from ...core.exceptions import ProviderDisabled

CHECKLIST = [
    ("store_page_draft", "Store page text drafted and reviewed"),
    ("capsule_art", "Capsule and library art meet Steamworks size specs"),
    ("trailer", "Trailer produced and reviewed"),
    ("build_tested", "Release build tested on a clean Windows machine"),
    ("depot_config", "Steam depot and build configuration prepared"),
    ("legal_ratings", "Legal text, EULA and content ratings completed"),
    ("human_release_approval", "Founder has approved the production release"),
]


def evaluate_checklist(evidence: dict[str, str]) -> list[dict]:
    """An item is done only if non-empty evidence text is provided for it."""
    return [{"id": i, "item": label, "done": bool((evidence.get(i) or "").strip()),
             "evidence": evidence.get(i, "")} for i, label in CHECKLIST]


def publish_build(*_args, **_kwargs):
    raise ProviderDisabled("Steam publishing is not implemented in Phase 1 and always requires "
                           "an approved production-release and external-publish approval")
