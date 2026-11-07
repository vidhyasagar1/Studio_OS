"""Phase 9: reports respect project isolation (they used to aggregate and expose every project to any caller)."""
import pytest

from studioos.core.exceptions import AuthenticationError, PermissionDenied
from tests.security.test_task_isolation import World

DENIED = (PermissionDenied, AuthenticationError)


@pytest.fixture
def w(orch):
    return World(orch)          # two members-only projects A and B with one task each, an outsider, viewer, reviewer, operator


def test_project_report_follows_project_membership(w):
    r = w.o.reports
    assert r.project_report(w.a.id, principal=w.owner_a)["project"]["name"] == "Project A"
    assert r.project_report(w.a.id, principal=w.viewer)["tasks_by_status"]                       # viewers read
    for who in (w.outsider, w.owner_b, None, "Vidhya", w.o.agent_principal("qa_engineer")):         # qa has no task in A
        with pytest.raises(DENIED):
            r.project_report(w.a.id, principal=who)
        with pytest.raises(DENIED):
            r.quality_report(w.a.id, principal=who)
    assert r.project_report(w.a.id, principal=w.o.identity.issue_system("reports"))["project"]["id"] == w.a.id


def test_studio_and_quality_totals_only_cover_visible_projects(w):
    r, o = w.o.reports, w.o
    def total(rep):
        return sum(rep["tasks_by_status"].values())
    both = total(r.studio_report(o.identity.issue_system("cli")))
    assert both == 2                                                    # one task in A, one in B
    assert total(r.studio_report(w.owner_a)) == 1 and total(r.studio_report(w.owner_b)) == 1
    assert total(r.studio_report(w.outsider)) == 0 and total(r.studio_report(None)) == 0
    assert r.studio_report(w.owner_a)["projects"] == 1 and r.studio_report(w.outsider)["projects"] == 0
    assert len(r.quality_report(None, w.owner_a)["tasks_without_acceptance_criteria"]) == 0
    legacy = o.tasks.create_project("Legacy")
    o.tasks.create_task(legacy.id, "Open work", acceptance_criteria=["x"])
    assert total(r.studio_report(None)) == 1                            # anonymous sees only the legacy open project
    assert total(r.studio_report(w.outsider)) == 1


def test_pending_approvals_and_audit_counts_hide_other_projects(w):
    from studioos.core.models import ActionCategory
    o = w.o
    o.approvals.request(ActionCategory.DESTRUCTIVE_OP, "B only", w.owner_b, project_id=w.b.id)
    o.approvals.request(ActionCategory.DESTRUCTIVE_OP, "studio wide", "agent:x")
    r = o.reports
    assert r.studio_report(o.identity.issue_system("cli"))["pending_approvals"] == 2
    assert r.studio_report(w.owner_b)["pending_approvals"] == 2
    assert r.studio_report(w.owner_a)["pending_approvals"] == 1                     # B's approval is not counted for A
    assert r.studio_report(w.outsider)["audit_entries"] < r.studio_report(o.identity.issue_system("cli"))["audit_entries"]
