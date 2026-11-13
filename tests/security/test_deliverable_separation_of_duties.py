"""Deliverable review: the author or submitter may not approve their own work while another eligible reviewer exists (the same rule as for
approvals, rule 10j). A one-person studio is not blocked; the approval is then recorded as self-reviewed. Found by a browser journey where
the author approved their own deliverable."""
import pytest

from studioos.core.exceptions import PermissionDenied


def submitted(o, project_id, author, title="Doc"):
    d = o.deliverables.create(project_id, "research_report", title, author, content="content")
    o.deliverables.submit(d.id, author)
    return d


def test_the_author_cannot_approve_while_another_eligible_reviewer_exists(orch):
    op, alice = orch.people.operator, orch.people.approver
    p = orch.projects.create_project("Studio P", "d", op)
    orch.access.add_member(p.id, alice.id, "reviewer", op)                          # Alice is an eligible reviewer here
    d = submitted(orch, p.id, op)
    with pytest.raises(PermissionDenied, match="separation of duties"):
        orch.deliverables.review(d.id, "approved", op)
    assert orch.deliverables.get(d.id).status == "in_review"
    denied = orch.audit.query(action_prefix="deliverable.self_approval_denied", project_id=p.id)
    assert len(denied) == 1 and denied[0].result == "denied"
    done = orch.deliverables.review(d.id, "approved", alice)                        # a different human can
    assert done.status == "approved" and done.approved_version == 1


def test_the_author_may_still_request_a_revision_or_reject_their_own_work(orch):
    op, alice = orch.people.operator, orch.people.approver
    p = orch.projects.create_project("Studio P", "d", op)
    orch.access.add_member(p.id, alice.id, "reviewer", op)
    d = submitted(orch, p.id, op)
    assert orch.deliverables.review(d.id, "revision_requested", op, "needs more").status == "revision"     # restrictive: allowed


def test_a_one_person_studio_is_not_blocked_but_the_self_review_is_recorded(orch):
    op = orch.people.operator
    p = orch.projects.create_project("Solo", "d", op)                                # nobody else is a member: no other eligible reviewer
    d = submitted(orch, p.id, op)
    assert orch.deliverables.review(d.id, "approved", op).status == "approved"
    ev = orch.audit.query(action_prefix="deliverable.approved", project_id=p.id)
    assert ev and ev[0].details.get("self_reviewed") is True


def test_a_reviewer_who_is_not_involved_is_never_marked_self_reviewed(orch):
    op, alice = orch.people.operator, orch.people.approver
    p = orch.projects.create_project("Studio P", "d", op)
    orch.access.add_member(p.id, alice.id, "reviewer", op)
    d = submitted(orch, p.id, op)
    orch.deliverables.review(d.id, "approved", alice)
    ev = orch.audit.query(action_prefix="deliverable.approved", project_id=p.id)
    assert ev and "self_reviewed" not in ev[0].details


def test_a_new_version_by_someone_else_changes_who_may_not_approve(orch):
    """The rule follows the CURRENT version: if the reviewer wrote or submitted it, they may not approve it."""
    op, alice = orch.people.operator, orch.people.approver
    p = orch.projects.create_project("Studio P", "d", op)
    orch.access.add_member(p.id, alice.id, "admin", op)                              # admin: can contribute AND review
    d = submitted(orch, p.id, op)
    orch.deliverables.review(d.id, "revision_requested", alice, "fix")
    orch.deliverables.new_version(d.id, alice, content="fixed by alice")
    orch.deliverables.submit(d.id, alice)
    with pytest.raises(PermissionDenied, match="separation of duties"):
        orch.deliverables.review(d.id, "approved", alice)                            # alice wrote and submitted version 2
    assert orch.deliverables.review(d.id, "approved", op).status == "approved"       # oscar did not
