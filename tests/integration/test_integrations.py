import subprocess

import pytest

from studioos.core.exceptions import AuthenticationError, PermissionDenied, ValidationFailed
from studioos.integrations import steam
from studioos.integrations.git import GitInspector
from studioos.integrations.unity import (asset_manifest, build_configuration, detect_unity_project,
                                         inspect_source_structure, parse_nunit_results, scene_manifest,
                                         validate_project)

NUNIT = """<?xml version="1.0" encoding="utf-8"?>
<test-run id="2" testcasecount="3" result="Failed" total="3" passed="2" failed="1" inconclusive="0" skipped="0">
  <test-suite type="Assembly" name="Tests.dll"><test-case name="a" result="Passed"/></test-suite>
</test-run>"""


@pytest.fixture
def unity(tmp_path):
    root = tmp_path / "MyGame"
    files = {
        "ProjectSettings/ProjectVersion.txt": "m_EditorVersion: 2022.3.28f1\nm_EditorVersionWithRevision: 2022.3.28f1 (abc)\n",
        "ProjectSettings/ProjectSettings.asset": "PlayerSettings:\n  companyName: Indie Co\n  productName: Relic Quest\n  bundleVersion: 0.1.0\n",
        "ProjectSettings/EditorBuildSettings.asset": "EditorBuildSettings:\n  m_Scenes:\n  - enabled: 1\n    path: Assets/Scenes/Main.unity\n  - enabled: 0\n    path: Assets/Scenes/Old.unity\n",
        "Packages/manifest.json": '{"dependencies": {}}',
        "Assets/Scripts/Player/PlayerController.cs": "class P {}",
        "Assets/Scripts/Game.asmdef": "{}",
        "Assets/Editor/Tool.cs": "class T {}",
        "Assets/Tests/FooTests.cs": "class F {}",
        "Assets/Stray.cs": "class S {}",
        "Assets/Scenes/Main.unity": "scene", "Assets/Scenes/Main.unity.meta": "m",
        "Assets/Scenes/Old.unity": "scene",
        "Assets/Art/hero.png": "png", "Assets/Art/hero.png.meta": "m",
    }
    for rel, content in files.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8")
    return root


def test_detect_and_validate(unity, tmp_path):
    info = detect_unity_project(unity)
    assert info and info.editor_version == "2022.3.28f1" and info.has_packages_manifest
    rep = validate_project(unity)
    assert rep.valid and not [i for i in rep.issues if i.severity == "error"]
    assert detect_unity_project(tmp_path) is None
    assert not validate_project(tmp_path).valid
    with pytest.raises(ValidationFailed):
        detect_unity_project(tmp_path / "nope")


def test_wrong_editor_version_is_an_error(unity):
    (unity / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 2021.3.1f1\n")
    rep = validate_project(unity)
    assert not rep.valid and any("2022.3" in i.message for i in rep.issues)


def test_source_structure(unity):
    s = inspect_source_structure(unity)
    assert s["cs_files"] == 4 and s["asmdefs"] == ["Scripts/Game.asmdef"]
    assert s["editor_scripts"] == 1 and s["test_scripts"] == 1
    assert s["scripts_outside_Scripts_folder"] == ["Stray.cs"]
    assert s["by_top_folder"]["Scripts"] == 1


def test_manifests_and_build_config(unity):
    scenes = {s["path"]: s for s in scene_manifest(unity)}
    assert scenes["Assets/Scenes/Main.unity"]["in_build_settings"] is True
    cfg = build_configuration(unity)
    assert cfg["product_name"] == "Relic Quest" and cfg["bundle_version"] == "0.1.0"
    assert [(s["path"], s["enabled"]) for s in cfg["scenes"]] == [
        ("Assets/Scenes/Main.unity", True), ("Assets/Scenes/Old.unity", False)]
    assets = asset_manifest(unity)
    assert assets["by_category"]["scene"] == 2 and assets["by_category"]["texture"] == 1
    assert "Assets/Scenes/Old.unity" in assets["missing_meta_files"]


def test_inspection_is_read_only(unity):
    before = sorted(p.relative_to(unity).as_posix() for p in unity.rglob("*"))
    validate_project(unity), inspect_source_structure(unity), scene_manifest(unity), asset_manifest(unity)
    assert before == sorted(p.relative_to(unity).as_posix() for p in unity.rglob("*"))


def test_nunit_ingestion_and_safety(orch, tmp_path, sandbox):
    p = orch.tasks.create_project("U")
    good = sandbox.evidence / "TestResult.xml"
    good.write_text(NUNIT)
    run = orch.unity.ingest_test_results(p.id, good, orch.people.owner)
    assert (run.total, run.passed, run.failed) == (3, 2, 1)
    assert orch.reports.quality_report(p.id)["unity_tests"] == {"runs": 1, "total": 3, "passed": 2, "failed": 1}
    evil = sandbox.evidence / "evil.xml"
    evil.write_text('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><test-run total="1" passed="1" failed="0"/>')
    with pytest.raises(ValidationFailed, match="DTD"):
        orch.unity.ingest_test_results(p.id, evil, orch.people.owner)
    wrong = sandbox.evidence / "wrong.xml"
    wrong.write_text("<other/>")
    with pytest.raises(ValidationFailed):
        parse_nunit_results(wrong)
    fallback = sandbox.evidence / "cases.xml"
    fallback.write_text('<test-run><test-case result="Passed"/><test-case result="Failed"/>'
                        '<test-case result="Skipped"/></test-run>')
    assert parse_nunit_results(fallback) == {"total": 3, "passed": 1, "failed": 1, "skipped": 1}


def test_build_records_require_evidence_and_a_verified_human(orch, sandbox):
    p = orch.tasks.create_project("B")
    u, owner = orch.unity, orch.people.owner
    assert u.record_build(p.id, "0.1.0", "planned", owner).status == "planned"
    for who in ("agent:release_manager", orch.agent_principal("release_manager"), orch.people.viewer):
        with pytest.raises((PermissionDenied, AuthenticationError)):        # recording is a human, project-aware act
            u.record_build(p.id, "0.1.1", "planned", who)
    with pytest.raises(ValidationFailed, match="evidence"):
        u.record_build(p.id, "0.1.0", "succeeded", owner)
    empty = sandbox.evidence / "empty.log"
    empty.write_text("")
    with pytest.raises(ValidationFailed, match="empty"):
        u.record_build(p.id, "0.1.0", "succeeded", owner, evidence_path=str(empty))
    log = sandbox.evidence / "build.log"
    log.write_text("Build succeeded")
    for bad in ("agent:release_manager", "Vidhya", orch.agent_principal("release_manager"), orch.people.viewer):
        with pytest.raises(PermissionDenied):
            u.record_build(p.id, "0.1.0", "succeeded", bad, evidence_path=str(log))
    b = u.record_build(p.id, "0.1.0", "succeeded", owner, evidence_path=str(log))
    assert b.status == "succeeded" and len(u.builds(p.id)) == 2
    with pytest.raises(ValidationFailed):
        u.record_build(p.id, "0.1.0", "shipped", owner)


def test_git_inspector_is_read_only_allowlist(tmp_path):
    def git(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-b", "develop")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "T")
    (tmp_path / "a.txt").write_text("x")
    git("add", "a.txt")
    git("commit", "-m", "first")
    (tmp_path / "b.txt").write_text("y")
    g = GitInspector(tmp_path)
    assert g.is_repo() and g.current_branch() == "develop"
    assert g.status_summary() == {"untracked": 1, "modified": 0, "total": 1}
    assert g.recent_commits(5)[0].endswith("first") and g.short_head()
    for bad in (("push", "origin", "main"), ("commit", "-m", "x"), ("status", "--porcelain", "; rm -rf /"),
                ("log", "--oneline", "--output=x.txt")):
        with pytest.raises(PermissionDenied):
            g.run_readonly(*bad)
    assert not (tmp_path / "x.txt").exists()
    with pytest.raises(ValidationFailed):
        GitInspector(tmp_path / "missing")


def test_steam_checklist_and_publish_disabled():
    items = steam.evaluate_checklist({"trailer": "link in docs", "capsule_art": "  "})
    done = {i["id"]: i["done"] for i in items}
    assert done["trailer"] and not done["capsule_art"] and not done["human_release_approval"]
    with pytest.raises(Exception, match="not implemented"):
        steam.publish_build("x")
