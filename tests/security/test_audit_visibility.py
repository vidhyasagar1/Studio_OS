"""Audit events are a data type of their own: entries about a members-only project (its creation, approvals, tasks) must not be
readable by callers who cannot view that project. Regression for the Approvals 'Audit trail' (unfiltered) and for events that
name their project only through the entity (`project.created`)."""
import pytest

from studioos.core.models import ActionCategory
from tests.security.test_insights_visibility import person, world  # noqa: F401  (fixture)


def about_secret(o, entries, secret):
    return [e for e in entries if o.insights._audit_project_of(e) == secret.id]


def test_non_member_sees_no_audit_entry_about_a_members_only_project(world):
    o, op, outsider, secret, legacy = world
    entries = o.insights.audit_events(outsider, limit=500)
    assert entries, "positive control: studio-wide entries must still be visible"
    assert not about_secret(o, entries, secret)
    assert not [e for e in entries if "Secret Studio" in str(e.details) or "HIDDEN" in str(e.details)]


def test_approval_audit_trail_is_filtered(world):
    o, op, outsider, secret, legacy = world
    seen = o.insights.audit_events(outsider, limit=500, category="approval")
    ids = {str(a.id) for a in o.approvals.list() if a.project_id == secret.id}
    assert ids and not [e for e in seen if e.entity_id in ids]
    assert {e.entity_id for e in seen} == {str(a.id) for a in o.approvals.list() if a.project_id is None}


def test_member_sees_the_projects_audit_entries(world):
    o, op, outsider, secret, legacy = world
    assert about_secret(o, o.insights.audit_events(op, limit=500), secret)


def test_signed_out_sees_no_audit_entries_at_all(world):
    o, *_ = world
    assert o.insights.audit_events(None, limit=500) == []


def test_overview_recent_audit_is_filtered(world):
    o, op, outsider, secret, legacy = world
    assert not about_secret(o, o.insights.overview(outsider)["recent_audit"], secret)
    assert o.insights.overview(None)["recent_audit"] == []
