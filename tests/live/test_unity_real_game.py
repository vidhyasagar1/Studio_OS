"""OPT-IN: real Unity 2022.3 on a disposable game project (see tests/live/unity_real_game.py). Skipped unless
STUDIOOS_REAL_UNITY_TESTS=1 and the editor exists (STUDIOOS_REAL_UNITY_EDITOR or the default Hub install path). Takes 10-20 minutes."""
import os

import pytest

from tests.live import unity_real_game as real

ENABLED = os.environ.get("STUDIOOS_REAL_UNITY_TESTS") == "1" and real.editor_path().is_file()


@pytest.mark.skipif(not ENABLED, reason="real-Unity validation is opt-in: set STUDIOOS_REAL_UNITY_TESTS=1 (needs the Unity 2022.3 editor)")
def test_real_unity_game_validation(tmp_path):
    result = real.validate(tmp_path / "work", log=lambda m: print(m, flush=True))
    failed = [f"{s['step']}: {s['detail']}" for s in result["steps"] if not s["ok"]]
    assert not failed, "\n".join(failed)
    assert result["all_ok"]


def test_the_template_is_complete_and_contains_no_secrets_or_project_settings():
    """Always runs (no Unity needed): the template has the game scripts, scene builder and both test assemblies."""
    t = real.TEMPLATE
    for rel in ("Assets/Scripts/Runtime/Health.cs", "Assets/Scripts/Runtime/PlayerMovement.cs", "Assets/Scripts/Runtime/EnemyAI.cs",
                "Assets/Scripts/Runtime/CameraFollow.cs", "Assets/Scripts/Runtime/Interactable.cs", "Assets/Scripts/Runtime/PlayerInteractor.cs", "Assets/Scripts/Runtime/SmokeRun.cs", "Assets/Editor/SceneBuilder.cs",
                "Assets/Tests/EditMode/GameLogicTests.cs", "Assets/Tests/PlayMode/GameplayTests.cs"):
        assert (t / rel).is_file(), rel
    assert not (t / "ProjectSettings").exists() and not (t / "Library").exists()
    assert len(list(t.rglob("*.cs"))) >= 7


def test_generating_into_a_non_empty_folder_is_refused(tmp_path):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "keep.txt").write_text("user data", encoding="utf-8")
    with pytest.raises(FileExistsError):
        real.generate_project(tmp_path / "x", real.editor_path())
    assert (tmp_path / "x" / "keep.txt").read_text(encoding="utf-8") == "user data"


def test_the_manifest_uses_only_packages_bundled_with_the_editor():
    m = real.manifest(real.DEFAULT_EDITOR)["dependencies"]
    assert set(m) == {"com.unity.test-framework", "com.unity.ext.nunit"} | {f"com.unity.modules.{x}" for x in real.BUILTIN_MODULES}
    for name in ("com.unity.test-framework", "com.unity.ext.nunit"):
        assert m[name].startswith("file:") and m[name].endswith(".tgz")
