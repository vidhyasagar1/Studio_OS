import dataclasses
import sqlite3

import pytest

from studioos.core.exceptions import (AuthenticationError, ConflictError, NotFoundError,
                                      PermissionDenied, ValidationFailed)
from studioos.core.models import MemoryScope as MS


@pytest.fixture
def m(orch):
    mem = orch.memory
    mem.o = orch
    mem.p1 = orch.tasks.create_project("One").id
    mem.p2 = orch.tasks.create_project("Two").id
    mem.owner = orch.people.owner
    mem.agent = lambda aid: orch.agent_principal(aid)
    return mem


def test_create_get_and_derived_provenance(m):
    e = m.create(MS.STUDIO, "principle", "honesty", "Report only what happened.", principal=m.owner,
                 tags=["core"], title="Honesty")
    assert e.version == 1 and e.trust == "human" and e.tags == ["core"]
    assert e.provenance["principal"] == "Vidhya" and e.provenance["principal_type"] == "human"
    assert e.provenance["verified"] is True
    assert m.find(MS.STUDIO, "principle", "honesty").id == e.id
    assert m.find(MS.STUDIO, "principle", "missing") is None
    with pytest.raises(NotFoundError):
        m.get(999)
    assert m.o.audit.query(action_prefix="memory.created")[0].actor_verified is True


@pytest.mark.parametrize("kw", [
    dict(scope=MS.STUDIO, category="quest"),
    dict(scope=MS.PROJECT, category="quest"),
    dict(scope=MS.STUDIO, category="policy", project_id=1),
    dict(scope=MS.AGENT, category="lesson"),
    dict(scope=MS.PROJECT, category="quest", project_id=999),
])
def test_target_validation(m, kw):
    with pytest.raises(Exception):
        m.create(key="k", content="c", principal=m.owner, **kw)


def test_versioning_history_and_conflict_detection(m):
    e = m.create(MS.PROJECT, "game_design", "loop", "v1 text", principal=m.owner, project_id=m.p1)
    e2 = m.update(e.id, "v2 text", principal=m.owner, expected_version=1, note="tighten")
    assert e2.version == 2 and m.get(e.id).content == "v2 text"
    with pytest.raises(ConflictError, match="version 2"):
        m.update(e.id, "stale", principal=m.o.people.approver, expected_version=1)
    with pytest.raises(ConflictError, match="already exists"):
        m.create(MS.PROJECT, "game_design", "loop", "dup", principal=m.owner, project_id=m.p1)
    hist = m.history(e.id)
    assert [h.version for h in hist] == [1, 2] and hist[0].content == "v1 text"
    assert hist[1].note == "tighten" and hist[1].updated_by == "Vidhya"
    assert m.get_version(e.id, 1).content == "v1 text"
    with pytest.raises(NotFoundError):
        m.get_version(e.id, 9)


def test_version_history_is_immutable(m):
    e = m.create(MS.PROJECT, "game_design", "loop", "v1", principal=m.owner, project_id=m.p1)
    m.update(e.id, "v2", principal=m.owner, expected_version=1)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        m.conn.execute("UPDATE memory_versions SET content='tampered'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        m.conn.execute("DELETE FROM memory_versions")
    assert [h.content for h in m.history(e.id)] == ["v1", "v2"]


def test_project_isolation(m):
    a = m.create(MS.PROJECT, "character", "hero", "Mira the ranger", principal=m.owner, project_id=m.p1)
    b = m.create(MS.PROJECT, "character", "hero", "Orin the smith", principal=m.owner, project_id=m.p2)
    m.create(MS.STUDIO, "standard", "naming", "PascalCase hero names", principal=m.owner)
    assert [e.content for e in m.list(project_id=m.p1)] == ["Mira the ranger"]
    assert [e.content for e in m.search("hero", project_id=m.p2, include_studio=False)] == ["Orin the smith"]
    texts = {e.content for e in m.search("hero", project_id=m.p1)}
    assert texts == {"PascalCase hero names", "Mira the ranger"}
    assert m.search("Mira", project_id=m.p2) == []
    assert m.search("anything", include_studio=False) == []
    assert m.search("%") == []
    assert m.find(MS.PROJECT, "character", "hero", project_id=m.p1).id == a.id
    # ID lookups are scoped too: project 2 cannot read project 1's entry by guessing its id
    assert m.get(b.id, project_id=m.p2).content == "Orin the smith"
    with pytest.raises(NotFoundError):
        m.get(a.id, project_id=m.p2)


def test_agent_cannot_obtain_human_trust_or_write_studio_memory(m):
    qa = m.agent("qa_engineer")
    with pytest.raises(TypeError):                              # the old escape hatch no longer exists
        m.create(MS.PROJECT, "quest", "q", "x", principal=qa, source_type="human", project_id=m.p1)
    with pytest.raises(TypeError):
        m.create(MS.PROJECT, "quest", "q", "x", author="Vidhya", project_id=m.p1)
    for scope, cat in ((MS.STUDIO, "policy"),):
        with pytest.raises(PermissionDenied, match="studio memory"):
            m.create(scope, cat, "evil", "x", principal=qa)
    e = m.create(MS.PROJECT, "quest", "q1", "agent idea", principal=qa, project_id=m.p1)
    assert e.trust == "ai_unverified" and e.provenance["principal"] == "agent:qa_engineer"
    sysp = m.o.identity.issue_system("importer")
    with pytest.raises(PermissionDenied, match="studio"):
        m.create(MS.STUDIO, "policy", "sys", "x", principal=sysp)
    assert m.create(MS.PROJECT, "quest", "q2", "sys note", principal=sysp, project_id=m.p1).trust == "system"


def test_human_roles_for_studio_memory(m):
    p = m.o.people
    with pytest.raises(PermissionDenied):                       # operator lacks write_studio_memory
        m.create(MS.STUDIO, "policy", "a", "x", principal=p.operator)
    with pytest.raises(PermissionDenied):
        m.create(MS.STUDIO, "policy", "a", "x", principal=p.viewer)
    assert m.create(MS.STUDIO, "policy", "b", "x", principal=p.approver).trust == "human"
    assert m.create(MS.STUDIO, "policy", "c", "x", principal=p.owner).trust == "human"
    assert m.create(MS.PROJECT, "quest", "q", "x", principal=p.operator, project_id=m.p1).trust == "human"
    with pytest.raises(PermissionDenied):
        m.create(MS.PROJECT, "quest", "q9", "x", principal=p.viewer, project_id=m.p1)


def test_name_strings_and_forged_principals_are_rejected(m):
    for bad in ("Vidhya", "agent:qa_engineer", None):
        with pytest.raises(AuthenticationError):
            m.create(MS.PROJECT, "quest", "q", "x", principal=bad, project_id=m.p1)
    real = m.agent("qa_engineer")
    forged_human = dataclasses.replace(real, id="Vidhya", type=m.owner.type, role="owner")
    with pytest.raises(AuthenticationError, match="signature"):
        m.create(MS.STUDIO, "policy", "evil", "x", principal=forged_human)
    escalated = dataclasses.replace(real, role="owner")
    with pytest.raises(AuthenticationError, match="signature"):
        m.create(MS.PROJECT, "quest", "q", "x", principal=escalated, project_id=m.p1)


def test_agent_memory_impersonation_blocked(m):
    own = m.create(MS.AGENT, "lesson", "l1", "tests first", principal=m.agent("qa_engineer"),
                   agent_id="qa_engineer")
    assert own.trust == "ai_unverified"
    with pytest.raises(PermissionDenied, match="own memory"):
        m.create(MS.AGENT, "lesson", "l2", "x", principal=m.agent("game_designer"), agent_id="qa_engineer")
    token = m.agent("qa_engineer")                       # still-valid token for an agent...
    m.o.agents.deactivate("qa_engineer", "Vidhya")       # ...that is deactivated afterwards
    with pytest.raises(PermissionDenied, match="inactive"):
        m.create(MS.AGENT, "lesson", "l3", "x", principal=token, agent_id="qa_engineer")
    with pytest.raises(ValidationFailed, match="not active"):
        m.o.agent_principal("qa_engineer")                # and no new token can be issued


def test_trust_elevation_only_by_authorized_human(m):
    human = m.create(MS.PROJECT, "quest", "q1", "Find the relic", principal=m.owner, project_id=m.p1)
    qa = m.agent("narrative_designer")
    edited = m.update(human.id, "Find the relic (rewritten by AI)", principal=qa, expected_version=1)
    assert edited.trust == "ai_unverified"                      # an agent edit downgrades the whole entry
    assert [e.id for e in m.search("relic", project_id=m.p1, unverified_only=True)] == [human.id]
    p = m.o.people
    for who in (qa, p.operator, p.viewer, "Vidhya", m.o.identity.issue_system("tester")):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            m.verify(human.id, who)
    assert m.get(human.id).trust == "ai_unverified"
    ok = m.verify(human.id, p.approver)
    assert ok.trust == "human" and ok.provenance["verified_by"] == "Alice Approver"
    with pytest.raises(ValidationFailed, match="already human_verified"):
        m.verify(human.id, p.approver)
    changes = m.o.audit.query(action_prefix="memory.provenance_changed")
    assert {(c.details["from_trust"], c.details["to_trust"]) for c in changes} == {
        ("human", "ai_unverified"), ("ai_unverified", "human")}
    assert all(c.actor_verified for c in changes)


def test_find_conflicts_by_title(m):
    for key, content, title in (("city_a", "Capital is Valen", "Capital city"),
                                ("city_b", "Capital is Orrin", "capital city"),
                                ("city_c", "same", "Dup"), ("city_d", "same", "Dup")):
        m.create(MS.PROJECT, "worldbuilding", key, content, principal=m.owner, project_id=m.p1, title=title)
    groups = m.find_conflicts(MS.PROJECT, m.p1)
    assert len(groups) == 1 and {e.key for e in groups[0]} == {"city_a", "city_b"}
    assert m.find_conflicts(MS.PROJECT, m.p2) == []


def test_import_markdown_is_confined_to_allowed_folders(m, sandbox):
    f = sandbox.imports / "gdd.md"
    f.write_text("# GDD\nfirst", encoding="utf-8")
    e = m.import_markdown_file(f, MS.PROJECT, "game_design", "gdd", m.owner, project_id=m.p1)
    assert e.provenance["source_ref"] == "gdd.md" and e.trust == "human"
    f.write_text("# GDD\nsecond", encoding="utf-8")
    again = m.import_markdown_file(f, MS.PROJECT, "game_design", "gdd", m.owner, project_id=m.p1)
    assert again.id == e.id and again.version == 2 and "second" in again.content
    for bad in (sandbox.outside / "x.md", sandbox.imports / "x.exe"):
        bad.write_text("nope")
        with pytest.raises((PermissionDenied, ValidationFailed)):
            m.import_markdown_file(bad, MS.STUDIO, "policy", "x", m.owner)
