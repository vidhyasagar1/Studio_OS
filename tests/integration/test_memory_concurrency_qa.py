"""QA: memory verification/supersede must be compare-and-set, so concurrent or stale callers cannot double-apply a move or
verify content they never saw."""
import pytest

from studioos.core.exceptions import ConflictError, StudioOSError, ValidationFailed
from studioos.core.models import MemoryScope
from tests.integration.test_concurrency_qa import run_parallel


@pytest.fixture
def mem(orch):
    proj = orch.projects.create_project("MemRace", "d", orch.people.operator)
    orch.access.add_member(proj.id, "Vidhya", "admin", orch.people.operator)          # the verifier is a project member

    def make(key, content="v1"):
        return orch.memory.create(MemoryScope.PROJECT, "game_design", key, content, project_id=proj.id,
                                  principal=orch.people.operator)
    return orch, proj, make


def events(orch, entry_id, to):
    return [e for e in orch.memory.verification_history(entry_id, orch.people.owner) if e.get("to_status") == to]


def test_concurrent_verify_applies_exactly_once(mem):
    orch, proj, make = mem
    e = make("k1")
    res = run_parallel([lambda: orch.memory.verify(e.id, orch.people.owner, "ok") for _ in range(6)])
    assert [r[0] for r in res].count("CRASH") == 0, res
    assert [r[0] for r in res].count("ok") == 1, res
    assert len(events(orch, e.id, "human_verified")) == 1, "verification must be recorded once"


def test_concurrent_review_applies_exactly_once(mem):
    orch, proj, make = mem
    e = make("k2")
    res = run_parallel([lambda: orch.memory.review(e.id, orch.people.operator, "ok") for _ in range(6)])
    assert [r[0] for r in res].count("CRASH") == 0, res
    assert [r[0] for r in res].count("ok") <= 1, res
    assert len(events(orch, e.id, "human_reviewed")) <= 1


def test_a_stale_verification_cannot_certify_content_that_changed_underneath(mem):
    """Human opens v1, someone edits to v2, the human clicks Verify: v2 must NOT become authoritative unseen."""
    orch, proj, make = mem
    e = make("k3", "original")
    stale = orch.memory.get(e.id, principal=orch.people.owner)                       # what the verifier looked at
    orch.memory.update(e.id, "edited after the human looked", principal=orch.people.operator, expected_version=stale.version)
    with pytest.raises((ConflictError, ValidationFailed)):
        orch.memory._set_status(stale, __import__("studioos.core.models", fromlist=["VerificationStatus"]).VerificationStatus.HUMAN_VERIFIED,
                                orch.people.owner, "stale", "memory.verified")
    assert orch.memory.get(e.id, principal=orch.people.owner).verification_status.value != "human_verified"


def test_concurrent_supersede_applies_once(mem):
    orch, proj, make = mem
    old, new = make("old"), make("new")
    res = run_parallel([lambda: orch.memory.supersede(old.id, new.id, orch.people.owner, "r") for _ in range(6)])
    assert [r[0] for r in res].count("CRASH") == 0, res
    assert [r[0] for r in res].count("ok") == 1, res
    assert len(events(orch, old.id, "superseded")) == 1


def test_concurrent_duplicate_create_yields_one_entry(mem):
    orch, proj, make = mem
    res = run_parallel([lambda: make("dup") for _ in range(6)])
    assert [r[0] for r in res].count("CRASH") == 0, res
    assert [r[0] for r in res].count("ok") == 1, res
    assert len([x for x in orch.memory.list(MemoryScope.PROJECT, project_id=proj.id, principal=orch.people.owner)
                if x.key == "dup"]) == 1


def test_concurrent_updates_with_the_same_expected_version_apply_once(mem):
    orch, proj, make = mem
    e = make("k5")
    res = run_parallel([lambda i=i: orch.memory.update(e.id, f"edit {i}", principal=orch.people.operator, expected_version=1)
                        for i in range(6)])
    assert [r[0] for r in res].count("CRASH") == 0, res
    assert [r[0] for r in res].count("ok") == 1, res
    assert orch.memory.get(e.id, principal=orch.people.owner).version == 2
