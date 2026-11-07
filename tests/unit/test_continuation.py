"""Continuation: recovery hardening, Unity build/asset validation and classification, provider activation gate.
Synthetic Unity project and stand-in editor only."""
import json
import sys
from pathlib import Path

import pytest

from studioos.core.exceptions import (AuthenticationError, PermissionDenied, ValidationFailed)
from studioos.core.models import ActionCategory, TaskStatus as S
from studioos.integrations.unity import csharp
from studioos.integrations.unity.runner import UnityRunner
from tests.unit.test_unity_phase7 import make_unity

DENIED = (PermissionDenied, AuthenticationError)


@pytest.fixture
def proj(orch):
    return orch.tasks.create_project("Continuation")


def failed_task(o, proj, error="timed out", idempotent=True):
    t = o.tasks.create_task(proj.id, "Flaky", acceptance_criteria=["x"], assignee_agent_id="game_designer")
    o.tasks.submit(t.id)
    o.tasks.refresh(proj.id)
    o.tasks.transition(t.id, S.IN_PROGRESS, o.people.operator)
    o.tasks.transition(t.id, S.FAILED, o.people.operator, "boom")
    o.recovery.record_failure(t.id, error, idempotent)
    return t


def in_progress(o, proj):
    t = o.tasks.create_task(proj.id, "Running", acceptance_criteria=["x"], assignee_agent_id="game_designer")
    o.tasks.submit(t.id)
    o.tasks.refresh(proj.id)
    o.tasks.transition(t.id, S.IN_PROGRESS, o.people.operator)
    return t


# ================================================================ recovery
def test_checkpoint_validation_detects_every_inconsistency(orch, proj):
    t = in_progress(orch, proj)
    good = orch.recovery.checkpoint(proj.id, "ok", {"step": 1}, t.id)
    assert orch.recovery.validate_checkpoint(good) == {"id": good, "valid": True, "problems": [], "label": "ok"}
    other = orch.tasks.create_project("Other")
    t2 = orch.tasks.create_task(other.id, "Elsewhere", acceptance_criteria=["x"])
    c = orch.conn
    now = "2026-01-01T00:00:00+00:00"
    bad_json = c.execute("INSERT INTO checkpoints (project_id,task_id,label,data,at) VALUES (?,?,?,?,?)",
                         (proj.id, t.id, "bad", "{not json", now)).lastrowid
    cross = c.execute("INSERT INTO checkpoints (project_id,task_id,label,data,at) VALUES (?,?,?,?,?)",
                      (proj.id, t2.id, "cross", "{}", now)).lastrowid
    future = c.execute("INSERT INTO checkpoints (project_id,task_id,label,data,at) VALUES (?,?,?,?,?)",
                       (proj.id, t.id, "future", "{}", "2999-01-01T00:00:00+00:00")).lastrowid
    dangling = c.execute("INSERT INTO checkpoints (project_id,task_id,label,data,at) VALUES (?,?,?,?,?)",
                         (proj.id, t.id, "dangling", json.dumps({"execution_id": 999, "run_id": "x"}), now)).lastrowid
    listlike = c.execute("INSERT INTO checkpoints (project_id,task_id,label,data,at) VALUES (?,?,?,?,?)",
                         (proj.id, t.id, "list", "[1,2]", now)).lastrowid
    assert "not valid JSON" in orch.recovery.validate_checkpoint(bad_json)["problems"][0]
    assert any("different project" in p for p in orch.recovery.validate_checkpoint(cross)["problems"])
    assert any("future" in p for p in orch.recovery.validate_checkpoint(future)["problems"])
    probs = orch.recovery.validate_checkpoint(dangling)["problems"]
    assert any("execution_id" in p for p in probs) and any("run_id" in p for p in probs)
    assert "not a JSON object" in orch.recovery.validate_checkpoint(listlike)["problems"][0]
    assert orch.recovery.validate_checkpoint(424242)["valid"] is False


def test_partial_work_detection(orch, proj):
    t = in_progress(orch, proj)
    kinds = lambda: sorted(w["kind"] for w in orch.recovery.partial_work(proj.id))     # noqa: E731
    assert kinds() == ["in_progress_without_execution"]
    ex = orch.executions.schedule(t.id, "deterministic", orch.people.operator)
    assert kinds() == ["unfinished_execution"]
    orch.executions.abandon(ex.id, orch.people.operator, "test")
    assert kinds() == []
    orch.conn.execute("INSERT INTO unity_runs (project_id,kind,started_at,requested_by) VALUES (?,?,?,?)",
                      (proj.id, "build", "t", "x"))
    assert kinds() == ["unity_run_without_outcome"]


def test_failed_task_inspection_gives_evidence_and_correct_advice(orch, proj):
    t = failed_task(orch, proj)
    r = orch.recovery.inspect_failed_task(t.id)
    assert r["status"] == "failed" and r["retries_left"] == 3 and r["advice"] == "retry is possible"
    assert r["failures"][0]["classification"] == "transient"
    pol = failed_task(orch, proj, error=PermissionDenied("nope"))
    assert "policy failure" in orch.recovery.inspect_failed_task(pol.id)["advice"]
    nonidem = failed_task(orch, proj, idempotent=False)
    assert "not idempotent" in orch.recovery.inspect_failed_task(nonidem.id)["advice"]
    assert "not failed" in orch.recovery.inspect_failed_task(in_progress(orch, proj).id)["advice"]


def test_resume_a_failed_task_follows_the_retry_rules(orch, proj):
    t = failed_task(orch, proj)
    with pytest.raises(ValidationFailed, match="reason"):
        orch.recovery.resume(t.id, orch.people.operator, " ")
    for who in (orch.people.viewer, orch.agent_principal("game_designer"), "Vidhya", None):
        with pytest.raises(DENIED):
            orch.recovery.resume(t.id, who, "try again")
    assert orch.recovery.resume(t.id, orch.people.operator, "network was down")["action"] == "retried"
    pol = failed_task(orch, proj, error=PermissionDenied("nope"))
    with pytest.raises(ValidationFailed, match="policy"):
        orch.recovery.resume(pol.id, orch.people.operator, "hopeful")
    nonidem = failed_task(orch, proj, idempotent=False)
    with pytest.raises(ValidationFailed, match="idempotent"):
        orch.recovery.resume(nonidem.id, orch.people.operator, "retry")
    assert orch.recovery.resume(nonidem.id, orch.people.operator, "verified not executed",
                                confirm_not_executed=True)["action"] == "retried"


def test_resume_an_interrupted_task_abandons_open_executions_only_with_confirmation(orch, proj):
    t = in_progress(orch, proj)
    with pytest.raises(ValidationFailed, match="nothing to resume"):
        orch.recovery.resume(t.id, orch.people.operator, "r", confirm_not_executed=True)
    ex = orch.executions.schedule(t.id, "deterministic", orch.people.operator)
    with pytest.raises(ValidationFailed, match="confirm_not_executed"):
        orch.recovery.resume(t.id, orch.people.operator, "crashed")
    assert orch.executions.get(ex.id).status.value == "scheduled"                       # untouched without confirmation
    out = orch.recovery.resume(t.id, orch.people.operator, "crashed", confirm_not_executed=True)
    assert out == {"action": "abandoned_unfinished_executions", "execution_ids": [ex.id]}
    assert orch.executions.get(ex.id).status.value == "failed"
    assert orch.recovery.checkpoints(proj.id)[0]["label"] == "resume"
    assert orch.recovery.partial_work(proj.id) == []                                     # nothing left unfinished


def test_resume_refuses_tasks_in_other_states(orch, proj):
    t = orch.tasks.create_task(proj.id, "Draft", acceptance_criteria=["x"])
    with pytest.raises(ValidationFailed, match="only failed tasks"):
        orch.recovery.resume(t.id, orch.people.operator, "r")


def test_restart_recovery_closes_interrupted_unity_runs_as_failed(orch, proj):
    orch.conn.execute("INSERT INTO unity_runs (project_id,kind,started_at,requested_by) VALUES (?,?,?,?)",
                      (proj.id, "build", "t", "x"))
    report = orch.recover_after_restart()
    assert report["unity_runs"] == [1]
    row = orch.conn.execute("SELECT status, detail FROM unity_runs").fetchone()
    assert row["status"] == "failed" and "not recorded as success" in row["detail"]
    assert orch.recover_after_restart()["unity_runs"] == []                              # idempotent
    assert orch.audit.query(action_prefix="unity.run_interrupted")[0].result == "failure"


# ================================================================ Unity build config / assets / classification
@pytest.fixture
def game(orch, proj, sandbox):
    g = make_unity(sandbox.unity, "ContGame")
    orch.unity_registry.register(proj.id, str(g), orch.people.operator)
    return g


def messages(report, sev):
    return [i["message"] for i in report["issues"] if i["severity"] == sev]


def test_build_configuration_validation(orch, proj, game):
    ok = orch.unity_registry.validate_build_configuration(proj.id)
    assert ok["buildable"] is True and ok["enabled_scenes"] == 1
    ebs = game / "ProjectSettings" / "EditorBuildSettings.asset"
    ebs.write_text("EditorBuildSettings:\n  m_Scenes: []\n", encoding="utf-8")
    r = orch.unity_registry.validate_build_configuration(proj.id)
    assert not r["buildable"] and any("no scenes" in m for m in messages(r, "error"))
    ebs.write_text("EditorBuildSettings:\n  m_Scenes:\n  - enabled: 0\n    path: Assets/Scenes/Main.unity\n", encoding="utf-8")
    assert any("disabled" in m for m in messages(orch.unity_registry.validate_build_configuration(proj.id), "error"))
    ebs.write_text("EditorBuildSettings:\n  m_Scenes:\n  - enabled: 1\n    path: Assets/Scenes/Gone.unity\n"
                   "  - enabled: 1\n    path: ../Escape.unity\n", encoding="utf-8")
    errs = messages(orch.unity_registry.validate_build_configuration(proj.id), "error")
    assert any("missing on disk" in m for m in errs) and any("outside Assets" in m for m in errs)
    (game / "ProjectSettings" / "ProjectSettings.asset").write_text("PlayerSettings:\n  bundleVersion: banana\n")
    warns = messages(orch.unity_registry.validate_build_configuration(proj.id), "warning")
    assert any("not numeric" in m for m in warns) and any("productName" in m for m in warns)
    (game / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 2021.3.1f1\n")
    assert any("2022.3" in m for m in messages(orch.unity_registry.validate_build_configuration(proj.id), "error"))


def test_asset_validation_reports_without_fixing(orch, proj, game):
    reg = orch.unity_registry
    (game / "Assets" / "A.png.meta").write_text("fileFormatVersion: 2\nguid: " + "a" * 32 + "\n")
    (game / "Assets" / "B.png.meta").write_text("fileFormatVersion: 2\nguid: " + "a" * 32 + "\n")        # same GUID
    (game / "Assets" / "A.png").write_text("png")
    (game / "Assets" / "Empty.txt").write_text("")
    before = sorted(p.name for p in game.rglob("*"))
    a = reg.add_asset(proj.id, "Hero", "texture", orch.people.operator)
    reg.set_asset_status(a.id, "in_production", orch.people.operator)
    reg.set_asset_status(a.id, "imported", orch.people.operator, location="Assets/Art/hero.png")
    (game / "Assets" / "Art" / "hero.png").unlink()                                                      # vanished
    r = reg.validate_assets(proj.id)
    assert r["valid"] is False and r["duplicate_guids"] == 1
    errs = messages(r, "error")
    assert any("duplicate GUID " + "a" * 32 in m for m in errs) and any("manifest asset missing" in m for m in errs)
    assert any("empty file: Assets/Empty.txt" in m for m in messages(r, "warning"))
    assert any("no .meta file" in m for m in messages(r, "warning"))
    assert sorted(p.name for p in game.rglob("*")) == [n for n in before if n != "hero.png"]    # nothing created or fixed


def test_diagnostics_are_classified_and_failure_markers_win():
    log = ("Assets/A.cs(1,1): error CS1002: ; expected\nAssets/A.cs(2,1): error CS0103: name missing\n"
           "Assets/A.cs(3,1): error CS0029: cannot convert\nAssets/B.cs(1,1): warning CS0618: obsolete\n"
           "Assets/B.cs(2,1): warning CS0168: unused\nAssets/C.cs(1,1): error CS9999: weird\n"
           "Shader error in 'X': syntax\nBuild Finished, Result: Failure.\n")
    r = csharp.ingest_compiler_log(log)
    assert r["by_category"]["errors"] == {"syntax": 1, "missing_reference": 1, "type_error": 1, "other": 1}
    assert r["by_category"]["warnings"] == {"obsolete": 1, "unused": 1}
    assert r["marker"] == "failure" and r["other_error_lines"] == 1
    assert csharp.result_marker("Build Finished, Result: Success.") == "success"
    assert csharp.result_marker("Build Finished, Result: Success.\nScripts have compiler errors") == "failure"
    assert csharp.result_marker("nothing relevant") is None


FAKE3 = r'''
import sys, pathlib
d = pathlib.Path(sys.argv[1]); mode = sys.argv[2]
log = "log\n"
if mode == "markerfail": log += "Build Finished, Result: Failure.\n"
if mode == "markerok": log += "Build Finished, Result: Success.\n"
(d / "unity.log").write_text(log)
if mode in ("markerfail", "markerok"): (d / "build").mkdir(exist_ok=True); (d / "build" / "Game.exe").write_bytes(b"MZ")
if mode == "testsfail":
    (d / "TestResult.xml").write_text('<test-run total="2" passed="1" failed="1" skipped="0">'
        '<test-case fullname="Game.Tests.Boom" result="Failed"><failure><message>expected 1 but was 2</message></failure></test-case>'
        '<test-case fullname="Game.Tests.Fine" result="Passed"/></test-run>')
'''


class Fake3(UnityRunner):
    allowed_editor_names = ("python.exe", "python", "python3")
    mode = "markerok"

    def build_argv(self, editor, project_path, kind, run_dir, **kw):
        super().build_argv(editor, project_path, kind, run_dir, **kw)
        script = run_dir.parent.parent.parent / "fake3.py"
        script.write_text(FAKE3, encoding="utf-8")
        return [sys.executable, str(script), str(run_dir), self.mode]


@pytest.fixture
def rig(orch, proj, game):
    orch.settings.unity_execution_enabled = True
    orch.settings.unity_editor_path = Path(sys.executable)
    orch.unity_registry.inspect(proj.id, orch.people.operator)
    task = orch.tasks.create_task(proj.id, "Build", acceptance_criteria=["x"])
    r = Fake3(orch.conn, orch.unity_registry, orch.identity, orch.fs, orch.settings, audit=orch.audit,
              policy=orch.policy, tasks=orch.tasks)
    return type("Rig", (), {"o": orch, "proj": proj, "task": task, "r": r, "game": game})


def test_a_failure_marker_in_the_log_overrides_exit_code_zero_and_output_presence(rig):
    rig.r.mode = "markerfail"
    run = rig.r.run_build(rig.proj.id, rig.o.people.operator, task_id=rig.task.id)
    assert run.status == "failed" and "reports a build failure" in run.detail
    rig.r.mode = "markerok"
    assert rig.r.run_build(rig.proj.id, rig.o.people.operator, task_id=rig.task.id).status == "succeeded"


def test_an_invalid_build_configuration_blocks_the_build_before_anything_starts(rig):
    (rig.game / "ProjectSettings" / "EditorBuildSettings.asset").write_text("EditorBuildSettings:\n  m_Scenes: []\n")
    with pytest.raises(ValidationFailed, match="build configuration is not valid"):
        rig.r.run_build(rig.proj.id, rig.o.people.operator, task_id=rig.task.id)
    assert rig.r.runs(rig.proj.id) == []


def test_failing_tests_are_named_in_the_run_detail(rig):
    rig.r.mode = "testsfail"
    run = rig.r.run_tests(rig.proj.id, rig.o.people.operator, task_id=rig.task.id)
    assert run.status == "failed" and (run.test_passed, run.test_failed) == (1, 1)
    assert "Game.Tests.Boom" in run.detail and "Fine" not in run.detail


def test_project_level_execution_authorization_follows_membership(orch, sandbox):
    strict = orch.projects.create_project("Strict unity", "", orch.people.operator)
    g = make_unity(sandbox.unity, "StrictGame")
    orch.unity_registry.register(strict.id, str(g), orch.people.operator)
    orch.unity_registry.inspect(strict.id, orch.people.operator)
    orch.settings.unity_execution_enabled = True
    orch.settings.unity_editor_path = Path(sys.executable)
    task = orch.tasks.create_task(strict.id, "Build", acceptance_criteria=["x"], actor=orch.people.operator)
    r = Fake3(orch.conn, orch.unity_registry, orch.identity, orch.fs, orch.settings, audit=orch.audit,
              policy=orch.policy, tasks=orch.tasks.for_component("unity_runner"))
    with pytest.raises(PermissionDenied, match="not a member"):
        r.run_build(strict.id, orch.people.approver, task_id=task.id)                    # global operate, no membership
    orch.access.add_member(strict.id, "Alice Approver", "reviewer", orch.people.operator)
    with pytest.raises(PermissionDenied, match="role 'reviewer' lacks 'execute'"):
        r.run_build(strict.id, orch.people.approver, task_id=task.id)
    orch.access.set_role(strict.id, "Alice Approver", "operator", orch.people.operator)
    assert r.run_build(strict.id, orch.people.approver, task_id=task.id).status == "succeeded"


# ================================================================ provider activation gate
SECRET = "sk" + "-" + "x" * 30                                   # built at runtime so no key-shaped literal is in the repo


def test_readiness_never_leaks_secrets_and_is_never_ready_without_a_client(orch, proj):
    from pydantic import SecretStr
    orch.settings.anthropic_api_key = SecretStr(SECRET)
    orch.settings.external_api_enabled = True
    r = orch.provider_activation.readiness("external_api", proj.id)
    assert SECRET not in json.dumps(r) and r["ready"] is False
    by = {c["check"]: c for c in r["checks"]}
    assert by["credentials configured"]["ok"] and by["explicitly enabled in configuration"]["ok"]
    assert not by["client implemented"]["ok"] and not by["activation approval"]["ok"]
    assert not by["project budget approved"]["ok"]
    assert r["status"] == "DISABLED"


def test_activation_request_files_two_critical_pending_approvals_for_authorized_people_only(orch):
    p = orch.projects.create_project("Prov game", "", orch.people.operator)
    out = orch.provider_activation.request_activation("external_api", p.id, orch.people.operator, "Need drafts")
    a, b = (orch.approvals.get(out["activation_approval_id"]), orch.approvals.get(out["data_transfer_approval_id"]))
    assert (a.category, b.category) == (ActionCategory.EXTERNAL_API_ACTIVATION, ActionCategory.EXTERNAL_DATA_TRANSFER)
    assert a.status.value == b.status.value == "pending" and a.risk.value == b.risk.value == "critical"
    assert a.evidence and b.evidence and a.project_id == p.id
    with pytest.raises(ValidationFailed, match="justification"):
        orch.provider_activation.request_activation("external_api", p.id, orch.people.operator, " ")
    for who in (orch.agent_principal("technical_director"), "Vidhya", None, orch.people.viewer):
        with pytest.raises(DENIED):
            orch.provider_activation.request_activation("external_api", p.id, who, "x")
    with pytest.raises(PermissionDenied, match="not a member"):
        orch.provider_activation.request_activation("external_api", p.id, orch.people.approver, "x")


def test_activation_is_refused_even_with_every_approval_and_config_and_consumes_nothing(orch):
    from pydantic import SecretStr
    p = orch.projects.create_project("Full house", "", orch.people.operator)
    out = orch.provider_activation.request_activation("external_api", p.id, orch.people.operator, "Need drafts")
    orch.access.add_member(p.id, orch.people.owner.id, "admin", orch.people.operator)     # approvals and activation need project rights
    for aid in out.values():
        orch.approvals.decide(aid, True, orch.people.owner, "ok")
    orch.access.add_member(p.id, "Alice Approver", "reviewer", orch.people.operator)      # budget approval = review
    orch.budget.set_approved_budget(p.id, 500, orch.people.approver)
    orch.settings.anthropic_api_key = SecretStr(SECRET)
    orch.settings.external_api_enabled = True
    orch.provider_activation.grant_project_permission("external_api", p.id, orch.people.operator, "needed for drafts")
    ready = orch.provider_activation.readiness("external_api", p.id, out["activation_approval_id"],
                                               out["data_transfer_approval_id"])
    assert [c["check"] for c in ready["checks"] if not c["ok"]] == ["client implemented"]
    with pytest.raises(PermissionDenied, match="client implemented"):
        orch.provider_activation.activate("external_api", p.id, orch.people.owner, out["activation_approval_id"],
                                          out["data_transfer_approval_id"])
    assert all(orch.approvals.is_valid_gate(aid, cat) for aid, cat in (
        (out["activation_approval_id"], ActionCategory.EXTERNAL_API_ACTIVATION),
        (out["data_transfer_approval_id"], ActionCategory.EXTERNAL_DATA_TRANSFER)))      # refusal consumed nothing
    assert orch.providers.get("external_api").status().value == "DISABLED"
    assert orch.audit.query(action_prefix="provider.activation_refused")[0].result == "denied"
    with pytest.raises(PermissionDenied):                                                # needs the studio owner permission
        orch.provider_activation.activate("external_api", p.id, orch.people.approver, 1, 2)
    with pytest.raises(PermissionDenied):                                                # and the policy still denies use
        orch.policy.enforce("provider", "use", principal=orch.people.owner, resource="external_api",
                            attrs={"status": orch.providers.get("external_api").status(), "external": True})


def test_provider_usage_is_recorded_as_non_money_by_trusted_callers_only(orch):
    p = orch.projects.create_project("Usage", "", orch.people.approver)
    system = orch.identity.issue_system("provider_runtime")
    rows = orch.provider_activation.record_usage("external_api", p.id, system, tokens=1200, calls=3)
    assert {r["kind"] for r in rows} == {"provider:external_api:tokens", "provider:external_api:calls"}
    assert orch.budget.summary(p.id).actual == 0.0                                          # usage is never money
    for who in (orch.agent_principal("technical_director"), "Vidhya", None, orch.people.viewer):
        with pytest.raises(DENIED):
            orch.provider_activation.record_usage("external_api", p.id, who, tokens=1)
    with pytest.raises(ValidationFailed):
        orch.provider_activation.record_usage("external_api", p.id, system)
