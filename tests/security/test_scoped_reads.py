"""Project data of the production area (deliverables, release plans, quality gates, Unity records, recovery checkpoints) is read through
`ScopedReads`, which enforces project visibility in the BACKEND. Independent of any dashboard selector or hidden control."""
import re
from pathlib import Path

import pytest

from studioos.core.exceptions import PermissionDenied
from tests.security.test_insights_visibility import person  # noqa: F401


@pytest.fixture
def world(orch):
    o, op = orch, orch.people.operator
    secret = o.projects.create_project("Secret Studio", "d", op)
    legacy = o.tasks.create_project("Legacy Open")
    d = o.deliverables.create(secret.id, "research_report", "ZQDELIVERABLE", op, content="ZQDELBODY")
    plan = o.releases.create(secret.id, "9.9.9", op)
    cp = o.recovery.checkpoint(secret.id, "ZQCHECKPOINT")
    o.quality.evaluate(secret.id, o.quality.gate_types()[0], op)
    open_d = o.deliverables.create(legacy.id, "research_report", "LEGACY-DELIVERABLE", op, content="x")
    outsider = person(o, "Olive Outsider", "viewer")
    return o, op, outsider, secret, legacy, d, plan, cp, open_d


def calls(R, secret, d, plan, cp):
    return {
        "deliverables": lambda: R.deliverables(secret.id), "versions": lambda: R.deliverable_versions(d.id),
        "reviews": lambda: R.deliverable_reviews(d.id), "unaccepted": lambda: R.unaccepted_completed_tasks(secret.id),
        "releases": lambda: R.releases(secret.id), "readiness": lambda: R.release_readiness(plan.id),
        "quality": lambda: R.quality_status(secret.id), "unity_project": lambda: R.unity_project(secret.id),
        "unity_assets": lambda: R.unity_assets(secret.id), "unity_runs": lambda: R.unity_runs(secret.id),
        "unity_builds": lambda: R.unity_builds(secret.id), "unity_tests": lambda: R.unity_test_runs(secret.id),
        "failure_report": lambda: R.failure_report(secret.id), "partial_work": lambda: R.partial_work(secret.id),
        "checkpoints": lambda: R.checkpoints(secret.id), "validate_cp": lambda: R.validate_checkpoint(cp),
    }


def test_members_can_read_and_the_data_is_really_there(world):
    o, op, outsider, secret, legacy, d, plan, cp, _ = world
    R = o.reads(op)
    assert [x.title for x in R.deliverables(secret.id)] == ["ZQDELIVERABLE"]       # positive control
    assert R.releases(secret.id)[0].version == "9.9.9"
    assert R.checkpoints(secret.id)[0]["label"] == "ZQCHECKPOINT"
    for name, call in calls(R, secret, d, plan, cp).items():
        call()                                                                       # none of them raise for a member


@pytest.mark.parametrize("who", ["outsider", "anonymous"])
def test_non_members_are_refused_by_every_scoped_read(world, who):
    o, op, outsider, secret, legacy, d, plan, cp, _ = world
    R = o.reads(outsider if who == "outsider" else None)
    for name, call in calls(R, secret, d, plan, cp).items():
        with pytest.raises(PermissionDenied):
            call()
    with pytest.raises(PermissionDenied):
        R.inspect_failed_task(1)


def test_denied_reads_are_audited_for_signed_in_callers(world):
    o, op, outsider, secret, *_ = world
    before = len(o.audit.query(action_prefix="project.access_denied", limit=500))
    with pytest.raises(PermissionDenied):
        o.reads(outsider).deliverables(secret.id)
    assert len(o.audit.query(action_prefix="project.access_denied", limit=500)) == before + 1


def test_forged_and_revoked_callers_are_refused(world):
    o, op, outsider, secret, *_ = world
    from dataclasses import replace
    try:
        forged = replace(op, role="owner", id="Someone Else")
    except TypeError:
        forged = op.model_copy(update={"id": "Someone Else"})
    with pytest.raises(PermissionDenied):
        o.reads(forged).deliverables(secret.id)


def test_revoked_membership_is_refused_immediately(world):
    o, op, outsider, secret, *_ = world
    o.access.add_member(secret.id, outsider.id, "viewer", op)
    assert o.reads(outsider).deliverables(secret.id)                                  # member: allowed
    o.access.remove_member(secret.id, outsider.id, op)
    with pytest.raises(PermissionDenied):
        o.reads(outsider).deliverables(secret.id)                                     # same session, membership revoked


def test_legacy_open_project_stays_readable_signed_out(world):
    o, op, outsider, secret, legacy, d, plan, cp, open_d = world
    assert [x.title for x in o.reads(None).deliverables(legacy.id)] == ["LEGACY-DELIVERABLE"]   # documented rule 10i


def test_dashboard_views_do_not_use_the_raw_production_services_for_reads():
    """The views must read project data only through o.reads(principal) (ScopedReads)."""
    raw = re.compile(r"\bo\.(deliverables|releases|quality|unity|unity_registry|recovery)\."
                     r"(list|get|versions|reviews|status|readiness|builds|test_runs|assets|find|runs|failure_report|partial_work|"
                     r"checkpoints|validate_checkpoint|inspect_failed_task|unaccepted_completed_tasks)\(")
    bad = []
    for f in (Path(__file__).parents[2] / "src/studioos/dashboard").rglob("*.py"):
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if raw.search(line):
                bad.append(f"{f.name}:{n}: {line.strip()[:80]}")
    assert not bad, bad
