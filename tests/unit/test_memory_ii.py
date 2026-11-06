"""Phase 5: verification ladder, authoritative protection, FTS retrieval, isolation, review/expiry, conflicts."""
import sqlite3

import pytest

from studioos.core.exceptions import (AuthenticationError, ConflictError, NotFoundError, PermissionDenied,
                                      ProviderDisabled, ValidationFailed)
from studioos.core.models import MemoryScope as MS, ProviderStatus, VerificationStatus as VS
from studioos.memory.embeddings import EmbeddingProvider, NullEmbeddingProvider


@pytest.fixture
def m(orch):
    mem = orch.memory
    mem.o, mem.p, mem.owner = orch, orch.people, orch.people.owner
    mem.p1, mem.p2 = orch.tasks.create_project("One").id, orch.tasks.create_project("Two").id
    mem.agent = orch.agent_principal
    return mem


def put(m, key, content="body", *, who=None, scope=MS.PROJECT, cat="game_design", project=None, **kw):
    who = who or m.owner
    if scope == MS.PROJECT:
        kw.setdefault("project_id", m.p1 if project is None else project)
    return m.create(scope, cat, key, content, principal=who, **kw)


# ------------------------------------------------------------------ statuses and ladder
def test_initial_status_is_derived_from_the_writer(m):
    human = put(m, "h", who=m.p.operator)
    agent = put(m, "a", who=m.agent("game_designer"), cat="quest")
    system = put(m, "s", who=m.o.identity.issue_system("importer"), cat="character")
    studio = put(m, "st", who=m.p.approver, scope=MS.STUDIO, cat="standard")
    assert [(e.verification_status, e.trust) for e in (human, agent, system, studio)] == [
        (VS.HUMAN_REVIEWED, "human"), (VS.AGENT_GENERATED, "ai_unverified"), (VS.UNVERIFIED, "system"),
        (VS.HUMAN_REVIEWED, "human")]
    assert {s.value for s in VS} == {"unverified", "agent_generated", "human_reviewed", "human_verified", "superseded"}
    for forbidden in ("verification_status", "trust", "source_type"):                      # never a caller input
        with pytest.raises(TypeError):
            m.create(MS.PROJECT, "quest", "z", "x", principal=m.agent("qa_engineer"), project_id=m.p1, **{forbidden: "human_verified"})


def test_review_then_verify_ladder_with_authority_and_history(m):
    e = put(m, "idea", who=m.agent("narrative_designer"), cat="quest", title="Idea")
    for who in (m.agent("qa_engineer"), "Vidhya", m.p.viewer, None):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            m.review(e.id, who)
    r = m.review(e.id, m.p.operator, "reads fine")
    assert (r.verification_status, r.trust, r.provenance["reviewed_by"]) == (VS.HUMAN_REVIEWED, "human", "Oscar Operator")
    with pytest.raises(ValidationFailed, match="already human_reviewed"):
        m.review(e.id, m.p.operator)
    with pytest.raises(PermissionDenied):                                                   # operators cannot certify
        m.verify(e.id, m.p.operator)
    v = m.verify(e.id, m.p.approver, "checked against the design doc")
    assert (v.verification_status, v.provenance["verified_by"]) == (VS.HUMAN_VERIFIED, "Alice Approver")
    with pytest.raises(ValidationFailed, match="already human_verified"):
        m.verify(e.id, m.owner)
    hist = m.verification_history(e.id)
    assert [(h["from_status"], h["to_status"], h["actor"]) for h in hist] == [
        (None, "agent_generated", "agent:narrative_designer"), ("agent_generated", "human_reviewed", "Oscar Operator"),
        ("human_reviewed", "human_verified", "Alice Approver")]
    acts = {a.action for a in m.o.audit.query(project_id=m.p1)}
    assert {"memory.created", "memory.reviewed", "memory.verified", "memory.provenance_changed"} <= acts
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        m.conn.execute("DELETE FROM memory_verification_events")


def test_agents_can_propose_but_never_certify_or_impersonate(m):
    e = put(m, "c", who=m.agent("worldbuilding_agent"), cat="worldbuilding")
    for call in (lambda: m.verify(e.id, m.agent("worldbuilding_agent")), lambda: m.review(e.id, m.agent("qa_engineer")),
                 lambda: m.supersede(e.id, put(m, "d", cat="quest").id, m.agent("qa_engineer"))):
        with pytest.raises(PermissionDenied):
            call()
    assert m.get(e.id).verification_status == VS.AGENT_GENERATED
    sysp = m.o.identity.issue_system("job")
    with pytest.raises(PermissionDenied):
        m.verify(e.id, sysp)


# ------------------------------------------------------------------ authoritative entries
def test_verified_entries_cannot_be_changed_by_agents_or_rewritten_silently(m):
    e = put(m, "canon", "The capital is Valen.", title="Capital")
    m.verify(e.id, m.p.approver)
    for who in (m.agent("worldbuilding_agent"), m.o.identity.issue_system("job")):
        with pytest.raises(PermissionDenied, match="cannot be changed by agents"):
            m.update(e.id, "The capital is Orrin.", principal=who, expected_version=1)
    with pytest.raises(PermissionDenied):                                                  # operator lacks verify_memory
        m.update(e.id, "The capital is Orrin.", principal=m.p.operator, expected_version=1)
    assert m.get(e.id).content == "The capital is Valen." and m.get(e.id).version == 1
    with pytest.raises(sqlite3.DatabaseError, match="verified memory cannot be rewritten"):   # nor by raw SQL
        m.conn.execute("UPDATE memory_entries SET content='tampered' WHERE id=?", (e.id,))
    with pytest.raises(sqlite3.DatabaseError, match="verified memory cannot be rewritten"):
        m.conn.execute("UPDATE memory_entries SET title='tampered' WHERE id=?", (e.id,))
    edited = m.update(e.id, "The capital is Orrin.", principal=m.p.approver, expected_version=1, note="retcon")
    assert edited.verification_status == VS.HUMAN_REVIEWED and edited.version == 2          # needs re-verification
    assert [h.content for h in m.history(e.id)] == ["The capital is Valen.", "The capital is Orrin."]
    assert "needs re-verification" in m.history(e.id)[1].note
    ch = m.o.audit.query(action_prefix="memory.provenance_changed", project_id=m.p1)[0]
    assert (ch.details["from_status"], ch.details["to_status"]) == ("human_verified", "human_reviewed")
    assert m.verification_history(e.id)[-1]["to_status"] == "human_reviewed"
    m.verify(e.id, m.p.approver)                                                           # explicit re-verification
    assert m.get(e.id).verification_status == VS.HUMAN_VERIFIED


def test_supersede_replaces_without_erasing(m):
    old, new = put(m, "v1", "old truth", title="Truth"), put(m, "v2", "new truth", title="Truth 2")
    for who in (m.p.operator, "Vidhya", m.agent("qa_engineer")):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            m.supersede(old.id, new.id, who)
    s = m.supersede(old.id, new.id, m.p.approver, "design v2 approved")
    assert (s.verification_status, s.superseded_by) == (VS.SUPERSEDED, new.id)
    assert [e.id for e in m.retrieve(project_id=m.p1, include_studio=False)] == [new.id]       # hidden by default
    assert old.id in [e.id for e in m.retrieve(project_id=m.p1, include_studio=False, include_superseded=True)]
    assert m.history(old.id)[0].content == "old truth"                                        # history preserved
    for fn in (lambda: m.update(old.id, "x", principal=m.owner, expected_version=1),
               lambda: m.supersede(old.id, new.id, m.owner), lambda: m.supersede(new.id, old.id, m.owner)):
        with pytest.raises(ValidationFailed, match="superseded"):
            fn()
    with pytest.raises(sqlite3.DatabaseError, match="superseded memory is final"):
        m.conn.execute("UPDATE memory_entries SET content='x' WHERE id=?", (old.id,))
    other = put(m, "elsewhere", project=m.p2)
    with pytest.raises(ValidationFailed, match="same scope/project"):
        m.supersede(new.id, other.id, m.owner)
    with pytest.raises(ValidationFailed):
        m.supersede(new.id, new.id, m.owner)


# ------------------------------------------------------------------ retrieval
def test_full_text_search_ranks_matches_and_follows_updates(m):
    a = put(m, "a", "dragon dragon dragon lair", title="Dragon")
    b = put(m, "b", "a small dragon appears once", title="Cave")
    c = put(m, "c", "elf village by the river", title="Village", cat="worldbuilding")
    assert [e.id for e in m.retrieve(project_id=m.p1, keyword="dragon", include_studio=False)] == [a.id, b.id]   # bm25 order
    assert [e.id for e in m.retrieve(project_id=m.p1, keyword="drag", include_studio=False)] == [a.id, b.id]    # prefix match
    assert [e.id for e in m.search("VILLAGE", project_id=m.p1)] == [c.id]                                       # case-insensitive
    assert [e.id for e in m.search("elf river", project_id=m.p1)] == [c.id]                                     # AND of tokens
    m.update(a.id, "wyvern nest", principal=m.owner, expected_version=1, title="Wyvern")
    assert [e.id for e in m.search("dragon", project_id=m.p1)] == [b.id]                                        # index follows edits
    assert [e.id for e in m.search("wyvern", project_id=m.p1)] == [a.id]
    assert m.search("", project_id=m.p1) == [] and m.search("   ", project_id=m.p1) == []


@pytest.mark.parametrize("hostile", ['" OR 1=1 --', "dragon OR secret", "NEAR(dragon secret)", "dragon*", "-dragon",
                                     "title:secret", "dragon AND", "(", '"', "'; DROP TABLE memory_entries;--",
                                     "\x00", "dragon" * 200, "%", "_"])
def test_search_input_cannot_inject_fts_operators_or_sql(m, hostile):
    put(m, "secret-entry", "dragon hoard", title="secret")
    put(m, "other", "unrelated", project=m.p2, title="secret")
    try:
        found = m.search(hostile, project_id=m.p1)
    except Exception as e:                                                                   # never an FTS/SQL syntax error
        pytest.fail(f"search raised {type(e).__name__}: {e}")
    assert all(e.project_id in (None, m.p1) for e in found)                                  # never another project
    assert m.conn.execute("SELECT COUNT(*) FROM memory_entries").fetchone()[0] == 2         # tables intact


def test_retrieve_filters_and_ordering(m):
    t1 = m.o.tasks.create_task(m.p1, "t1", acceptance_criteria=["c"]).id
    a = put(m, "a", "alpha", cat="game_design", related_tasks=[t1])
    b = put(m, "b", "beta", cat="quest", who=m.agent("narrative_designer"))
    c = put(m, "c", "gamma", cat="game_design", expires_at="2000-01-01")
    m.verify(a.id, m.p.approver)
    r = lambda **kw: [e.id for e in m.retrieve(project_id=m.p1, include_studio=False, **kw)]
    assert set(r()) == {a.id, b.id}                                                          # expired hidden by default
    assert set(r(include_expired=True)) == {a.id, b.id, c.id}
    assert r(category="quest") == [b.id] and r(task_id=t1) == [a.id] and r(task_id=99999) == []
    assert r(min_verification=VS.HUMAN_REVIEWED) == [a.id] and r(min_verification=VS.AGENT_GENERATED) in ([a.id, b.id], [b.id, a.id])
    assert r(statuses=[VS.AGENT_GENERATED]) == [b.id] and r(trust_level="ai_unverified") == [b.id]
    assert r(version=2) == [] and set(r(version=1)) == {a.id, b.id}
    assert r(scope=MS.STUDIO) == [] and r(limit=1) in ([a.id], [b.id])
    newest_first = r()
    assert newest_first == sorted(newest_first, key=lambda i: (m.get(i).updated_at, i), reverse=True)
    m.update(b.id, "beta v2", principal=m.agent("narrative_designer"), expected_version=1)
    assert r(version=2) == [b.id]
    assert r(recent_first=False)[0] in (a.id, b.id)
    assert m.retrieve() == [] and [e.id for e in m.retrieve(include_studio=True)] == []         # no studio entries yet


def test_project_and_agent_isolation_in_retrieval(m):
    a = put(m, "shared-word", "launchcode alpha", project=m.p1)
    b = put(m, "shared-word", "launchcode beta", project=m.p2)
    s = put(m, "studio-rule", "launchcode studio", scope=MS.STUDIO, cat="policy")
    ag = m.create(MS.AGENT, "lesson", "tip", "launchcode agent tip", principal=m.agent("qa_engineer"), agent_id="qa_engineer")
    ids = lambda **kw: {e.id for e in m.retrieve(keyword="launchcode", **kw)}
    assert ids(project_id=m.p1) == {a.id, s.id} and ids(project_id=m.p2) == {b.id, s.id}
    assert ids() == {s.id} and ids(include_studio=False) == set()                              # nothing leaks without a project
    assert ids(project_id=m.p1, agent_id="qa_engineer") == {a.id, s.id, ag.id}
    assert ids(project_id=m.p1, agent_id="game_designer") == {a.id, s.id}                      # other agent's memory stays private
    assert {e.id for e in m.search("launchcode", project_id=m.p2)} == {b.id, s.id}
    with pytest.raises(NotFoundError):
        m.get(a.id, project_id=m.p2)
    t_other = m.o.tasks.create_task(m.p2, "other", acceptance_criteria=["c"]).id
    with pytest.raises(PermissionDenied, match="project boundary"):
        put(m, "x", related_tasks=[t_other])
    with pytest.raises(NotFoundError):
        put(m, "y", related_tasks=[424242])
    with pytest.raises(ValidationFailed):
        put(m, "z", related_tasks=[True])


def test_review_and_expiry_policy(m):
    soon = put(m, "soon", "x", review_after="2000-01-01")
    later = put(m, "later", "y", review_after="2999-01-01")
    assert [e.id for e in m.due_for_review(project_id=m.p1)] == [soon.id]
    assert {e.id for e in m.due_for_review(now="3000-01-01T00:00:00", project_id=m.p1)} == {soon.id, later.id}
    m.supersede(soon.id, put(m, "soon2", "x2").id, m.owner)
    assert m.due_for_review(project_id=m.p1) == []                                           # superseded entries need no review
    for bad in ("tomorrow", "2026-13-40"):
        with pytest.raises(ValidationFailed, match="ISO"):
            put(m, f"bad-{bad}", review_after=bad)
        with pytest.raises(ValidationFailed, match="ISO"):
            put(m, f"bad2-{bad}", expires_at=bad)


def test_agent_generated_memory_never_reaches_agent_context_as_authority(m):
    t = m.o.tasks.create_task(m.p1, "ctx", acceptance_criteria=["c"], assignee_agent_id="qa_engineer")
    put(m, "agent-claim", "The boss is immortal.", who=m.agent("narrative_designer"), cat="character", title="Boss")
    human = put(m, "human-fact", "The boss can be defeated.", cat="character", title="Boss rule")
    m.verify(human.id, m.p.approver)
    ctx = m.o.runtime.prepare_context(t.id)
    assert [x["id"] for x in ctx["memory"]] == [human.id] and ctx["memory"][0]["verification"] == "human_verified"
    assert "immortal" not in str(ctx)


# ------------------------------------------------------------------ conflicts
def test_conflicts_are_detected_persisted_and_reported_for_humans(m):
    a = put(m, "city-a", "The capital is Valen.", title="Capital city", cat="worldbuilding")
    b = put(m, "city-b", "The capital is Orrin.", title="capital CITY", cat="worldbuilding", who=m.agent("worldbuilding_agent"))
    assert m.conflicts(m.p1)[0].entry_a == a.id and m.conflicts(m.p1)[0].entry_b == b.id
    put(m, "same-a", "identical", title="Same")
    put(m, "same-b", "identical", title="Same")
    put(m, "other-proj", "The capital is Zed.", title="Capital city", project=m.p2, cat="worldbuilding")
    assert len(m.conflicts(m.p1)) == 1 and m.conflicts(m.p2) == []                          # identical text / other project: none
    m.verify(a.id, m.p.approver)
    rep = m.conflict_report(m.p1)
    assert len(rep) == 1 and rep[0]["kind"] == "title_content_mismatch" and rep[0]["status"] == "open"
    sides = {s["id"]: s for s in rep[0]["entries"]}
    assert sides[a.id]["verification_status"] == "human_verified" and sides[b.id]["verification_status"] == "agent_generated"
    assert sides[b.id]["author"] == "agent:worldbuilding_agent" and "Valen" in sides[a.id]["content_excerpt"]
    assert f"#{a.id}" in rep[0]["recommendation"] and "a human must confirm" in rep[0]["recommendation"]
    assert m.get(a.id).content == "The capital is Valen." and m.get(b.id).content == "The capital is Orrin."   # nothing overwritten
    assert m.o.audit.query(action_prefix="memory.conflict_detected", project_id=m.p1)
    m.update(b.id, "The capital is Orrin (revised).", principal=m.agent("worldbuilding_agent"), expected_version=1)
    assert len(m.conflicts(m.p1)) == 1                                                       # not duplicated on edit


def test_equal_verification_levels_ask_a_human_to_choose(m):
    put(m, "x1", "version one", title="Rule")
    put(m, "x2", "version two", title="Rule")
    assert "same verification level" in m.conflict_report(m.p1)[0]["recommendation"]


def test_conflict_resolution_needs_authority_and_never_deletes(m):
    a = put(m, "a", "Keep me", title="Quest rule", cat="quest")
    b = put(m, "b", "Replace me", title="Quest rule", cat="quest")
    c = m.conflicts(m.p1)[0]
    for who in (m.p.operator, m.agent("narrative_designer"), "Vidhya", m.p.viewer):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            m.resolve_conflict(c.id, who, a.id)
    with pytest.raises(ValidationFailed, match="one of the conflicting"):
        m.resolve_conflict(c.id, m.p.approver, 99999)
    done = m.resolve_conflict(c.id, m.p.approver, a.id, "design lead decision")
    assert done.status == "resolved" and done.resolved_by == "Alice Approver" and f"kept #{a.id}" in done.resolution
    assert m.get(b.id).verification_status == VS.SUPERSEDED and m.get(b.id).superseded_by == a.id
    assert m.get(b.id).content == "Replace me" and m.history(b.id)                           # preserved, not deleted
    assert m.conflict_report(m.p1) == [] and m.conflicts(m.p1, status="resolved")[0].id == c.id
    with pytest.raises(ValidationFailed, match="already resolved"):
        m.resolve_conflict(c.id, m.p.approver, a.id)
    with pytest.raises(NotFoundError):
        m.resolve_conflict(9999, m.p.approver, a.id)


def test_conflicts_can_be_dismissed_with_a_reason(m):
    put(m, "a", "one", title="Dup title")
    put(m, "b", "two", title="Dup title")
    cid = m.conflicts(m.p1)[0].id
    with pytest.raises(PermissionDenied):
        m.dismiss_conflict(cid, m.p.operator, "not a conflict")
    with pytest.raises(ValidationFailed, match="reason"):
        m.dismiss_conflict(cid, m.p.approver, " ")
    d = m.dismiss_conflict(cid, m.p.approver, "different sections, same heading")
    assert d.status == "dismissed" and m.conflict_report(m.p1) == []
    with pytest.raises(ValidationFailed, match="not open"):
        m.dismiss_conflict(cid, m.p.approver, "again")


# ------------------------------------------------------------------ semantic interface
def test_semantic_retrieval_is_an_honest_interface_only(m):
    assert isinstance(m.semantic, NullEmbeddingProvider) and m.semantic.status() == ProviderStatus.NOT_CONFIGURED
    assert isinstance(m.semantic, EmbeddingProvider)
    with pytest.raises(ProviderDisabled, match="no embedding provider"):
        m.semantic_search("anything")
    assert m.search("anything", project_id=m.p1) == []                                       # keyword search is unaffected
