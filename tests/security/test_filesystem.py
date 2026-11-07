"""Dashboard/CLI path inputs are confined to configured folders."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from studioos.core.config import PROJECT_ROOT, Settings, load_settings
from studioos.core.exceptions import PermissionDenied, ValidationFailed
from studioos.core.fs_policy import FileAccessPolicy
from studioos.core.models import MemoryScope as MS


@pytest.fixture
def pol(sandbox):
    return FileAccessPolicy([sandbox.unity], [sandbox.imports], [sandbox.evidence])


def test_defaults_are_narrow_project_folders():
    s = Settings()
    assert s.unity_roots == [PROJECT_ROOT / "unity"]
    assert set(s.import_roots) == {PROJECT_ROOT / "memory", PROJECT_ROOT / "projects"}
    assert s.evidence_roots == [PROJECT_ROOT / "data" / "evidence"]
    for roots in (s.unity_roots, s.import_roots, s.evidence_roots):
        assert all(r != Path(r.anchor) and PROJECT_ROOT in r.parents for r in roots)   # never a drive root


def test_env_configures_roots(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    s = load_settings(env={"STUDIOOS_UNITY_ROOTS": f"{a}{os.pathsep}{b}", "STUDIOOS_IMPORT_ROOTS": str(a),
                           "STUDIOOS_EVIDENCE_ROOTS": str(b)}, env_file=tmp_path / "none")
    assert s.unity_roots == [a, b] and s.import_roots == [a] and s.evidence_roots == [b]


def test_inside_allowed_folder_is_accepted(pol, sandbox):
    d = sandbox.unity / "Game" / "Assets"
    d.mkdir(parents=True)
    f = sandbox.imports / "notes.md"
    f.write_text("hello")
    assert pol.resolve("unity", sandbox.unity, must_be="dir") == sandbox.unity.resolve()
    assert pol.resolve("unity", d, must_be="dir") == d.resolve()
    assert pol.resolve("import", f, must_be="file", suffixes={".md"}) == f.resolve()
    assert pol.resolve("evidence", sandbox.unity / "Game", must_be="dir")          # unity roots count as evidence roots


def test_outside_absolute_paths_are_denied_with_a_helpful_message(pol, sandbox):
    f = sandbox.outside / "secret.md"
    f.write_text("x")
    with pytest.raises(PermissionDenied, match="outside the allowed folders for import"):
        pol.resolve("import", f, must_be="file")
    with pytest.raises(PermissionDenied, match="allowed_imports"):                 # tells the user what IS allowed
        pol.resolve("import", sandbox.outside, must_be="dir")
    sys_dir = Path(os.environ.get("SystemRoot", "C:\\Windows"))
    for kind in ("unity", "import", "evidence"):
        with pytest.raises(PermissionDenied):
            pol.resolve(kind, sys_dir, must_be="dir")


@pytest.mark.parametrize("raw", [
    "..", "../x", "a/../../b", "..\\..\\Windows", "{root}/sub/../../outside",      # traversal, even if it would land inside
    "relative/path.md", "notes.md", "~", "", "   ", "\x00", "{root}/a\x00b.md",
    "\\\\server\\share\\x.md", "//server/share/x.md", "\\\\?\\C:\\Windows\\win.ini", "\\\\.\\PhysicalDrive0",
    "{root}/notes.md:hidden", "C:notes.md", "1:\\x.md", None, 12, ["a"],
])
def test_malformed_and_traversal_paths_are_rejected(pol, sandbox, raw):
    (sandbox.imports / "notes.md").write_text("x")
    if isinstance(raw, str):
        raw = raw.replace("{root}", str(sandbox.imports))
    with pytest.raises((PermissionDenied, ValidationFailed)):
        pol.resolve("import", raw, must_be="file")


def test_nonexistent_and_wrong_type(pol, sandbox):
    with pytest.raises(ValidationFailed, match="does not exist"):
        pol.resolve("import", sandbox.imports / "missing.md", must_be="file")
    with pytest.raises(ValidationFailed, match="regular file"):
        pol.resolve("import", sandbox.imports, must_be="file")
    f = sandbox.imports / "a.md"
    f.write_text("x")
    with pytest.raises(ValidationFailed, match="directory"):
        pol.resolve("import", f, must_be="dir")
    with pytest.raises(ValidationFailed, match="unknown path purpose"):
        pol.resolve("anything", f)


def test_file_type_size_and_emptiness(pol, sandbox):
    md, exe, empty, big = (sandbox.imports / n for n in ("a.md", "a.exe", "e.md", "big.md"))
    md.write_text("ok")
    exe.write_text("MZ")
    empty.write_text("")
    big.write_bytes(b"x" * 1001)
    assert pol.resolve("import", md, suffixes={".md"}, max_bytes=1000)
    with pytest.raises(ValidationFailed, match="not allowed"):
        pol.resolve("import", exe, suffixes={".md"})
    with pytest.raises(ValidationFailed, match="empty"):
        pol.resolve("import", empty, non_empty=True)
    with pytest.raises(ValidationFailed, match="too large"):
        pol.resolve("import", big, max_bytes=1000)
    assert pol.resolve("import", sandbox.imports / "A.MD".lower(), suffixes={".md"})   # suffix compare is case-insensitive


def test_symlink_and_junction_escapes_are_blocked(pol, sandbox):
    target = sandbox.outside / "secret.md"
    target.write_text("top secret")
    link = sandbox.imports / "innocent.md"
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted on this machine")
    with pytest.raises(PermissionDenied, match="outside"):
        pol.resolve("import", link, must_be="file", suffixes={".md"})
    dlink = sandbox.imports / "dirlink"
    try:
        os.symlink(sandbox.outside, dlink, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlink creation not permitted")
    with pytest.raises(PermissionDenied, match="outside"):
        pol.resolve("import", dlink / "secret.md", must_be="file")


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS junctions are Windows-only")
def test_ntfs_junction_escape_is_blocked(pol, sandbox):
    junction = sandbox.imports / "junc"
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(sandbox.outside)], capture_output=True)
    if r.returncode != 0:
        pytest.skip("cannot create junction here")
    (sandbox.outside / "x.md").write_text("secret")
    with pytest.raises(PermissionDenied, match="outside"):
        pol.resolve("import", junction / "x.md", must_be="file")


def test_prefix_lookalike_directory_is_not_inside(sandbox):
    sibling = sandbox.imports.parent / (sandbox.imports.name + "_evil")
    sibling.mkdir()
    (sibling / "x.md").write_text("x")
    pol = FileAccessPolicy(import_roots=[sandbox.imports])
    with pytest.raises(PermissionDenied):                                     # 'allowed_imports_evil' must not match
        pol.resolve("import", sibling / "x.md", must_be="file")


def test_empty_policy_denies_everything(sandbox):
    f = sandbox.imports / "a.md"
    f.write_text("x")
    with pytest.raises(PermissionDenied, match="none configured"):
        FileAccessPolicy().resolve("import", f)


# ---------------------------------------------------------------- the four affected features
def test_unity_validation_is_confined(orch, sandbox):
    proj = sandbox.unity / "Game"
    (proj / "Assets").mkdir(parents=True)
    (proj / "ProjectSettings").mkdir()
    (proj / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.28f1\n")
    assert orch.unity_validate(str(proj), orch.people.owner).valid
    assert "cs_files" in orch.unity_inspect(str(proj), orch.people.owner)
    outside_proj = sandbox.outside / "Other"
    (outside_proj / "Assets").mkdir(parents=True)
    (outside_proj / "ProjectSettings").mkdir()
    (outside_proj / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.28f1\n")
    for fn in (orch.unity_validate, orch.unity_inspect):
        with pytest.raises(PermissionDenied):
            fn(str(outside_proj), orch.people.owner)
        with pytest.raises(PermissionDenied):
            fn(str(proj / ".." / ".." / "outside" / "Other"), orch.people.owner)
        with pytest.raises(PermissionDenied):
            fn("C:\\Windows", orch.people.owner)


def test_xml_ingestion_is_confined(orch, sandbox):
    p = orch.tasks.create_project("X")
    xml = '<test-run total="1" passed="1" failed="0"/>'
    (sandbox.outside / "r.xml").write_text(xml)
    (sandbox.evidence / "r.xml").write_text(xml)
    (sandbox.evidence / "r.txt").write_text(xml)
    with pytest.raises(PermissionDenied):
        orch.unity.ingest_test_results(p.id, sandbox.outside / "r.xml", orch.people.owner)
    with pytest.raises(PermissionDenied, match="not allowed"):          # the policy door reports path-policy refusals
        orch.unity.ingest_test_results(p.id, sandbox.evidence / "r.txt", orch.people.owner)
    assert orch.unity.ingest_test_results(p.id, sandbox.evidence / "r.xml", orch.people.owner).passed == 1
    (sandbox.evidence / "huge.xml").write_bytes(b"<a>" + b"x" * 20_000_001)
    with pytest.raises(PermissionDenied, match="too large"):
        orch.unity.ingest_test_results(p.id, sandbox.evidence / "huge.xml", orch.people.owner)


def test_markdown_import_is_confined(orch, sandbox):
    proj = orch.tasks.create_project("M").id
    (sandbox.outside / "x.md").write_text("secret")
    (sandbox.imports / "ok.md").write_text("fine")
    with pytest.raises(PermissionDenied):
        orch.memory.import_markdown_file(sandbox.outside / "x.md", MS.PROJECT, "game_design", "k",
                                         orch.people.owner, project_id=proj)
    assert orch.memory.import_markdown_file(sandbox.imports / "ok.md", MS.PROJECT, "game_design", "k",
                                            orch.people.owner, project_id=proj).content == "fine"


def test_build_evidence_is_confined_and_not_an_existence_oracle(orch, sandbox):
    p = orch.tasks.create_project("B")
    (sandbox.outside / "build.log").write_text("ok")
    real_msg = missing_msg = ""
    for target, label in ((sandbox.outside / "build.log", "real"), (sandbox.outside / "nope.log", "missing")):
        with pytest.raises(PermissionDenied) as e:
            orch.unity.record_build(p.id, "1", "failed", orch.people.owner, evidence_path=str(target))
        if label == "real":
            real_msg = str(e.value)
        else:
            missing_msg = str(e.value)
    assert real_msg == missing_msg                                    # identical answer: no existence oracle


def test_cli_unity_check_rejects_outside_roots(tmp_path, monkeypatch, capsys):
    from studioos.studio.main import main
    monkeypatch.setenv("STUDIOOS_DB_PATH", str(tmp_path / "c.db"))
    monkeypatch.setenv("STUDIOOS_LOG_DIR", str(tmp_path / "l"))
    monkeypatch.setenv("STUDIOOS_UNITY_ROOTS", str(tmp_path / "unity_ok"))
    (tmp_path / "unity_ok").mkdir()
    from studioos.core.database import init_db
    from studioos.core.identity import IdentityService
    from tests.conftest import PASSPHRASE
    c = init_db(tmp_path / "c.db")
    IdentityService(c).create_operator("Vidhya", "owner", PASSPHRASE)       # the CLI now needs a signed-in operator
    c.close()
    monkeypatch.setenv("STUDIOOS_OPERATOR", "Vidhya")
    monkeypatch.setenv("STUDIOOS_OPERATOR_PASSPHRASE", PASSPHRASE)
    assert main(["unity-check", str(tmp_path)]) == 1
    assert "outside the allowed folders" in capsys.readouterr().err


def test_dashboard_is_configured_to_listen_on_localhost_only():
    """Streamlit binds every interface by default; the dashboard has no TLS/remote hardening, so it must not."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    cfg = (root / ".streamlit" / "config.toml").read_text(encoding="utf-8")
    assert 'address = "localhost"' in cfg
    import re
    for script in ("run_dashboard.bat", "run_dashboard.sh"):                    # only a LOOPBACK address is acceptable, never 0.0.0.0
        text = (root / "scripts" / script).read_text(encoding="utf-8")
        assert re.search(r"--server\.address (localhost|127\.0\.0\.1)(\s|$)", text), script
        assert "0.0.0.0" not in text
    ops = (root / "src" / "studioos" / "studio" / "ops.py").read_text(encoding="utf-8")        # the background start (WP11)
    assert '"--server.address", "127.0.0.1"' in ops and "0.0.0.0" not in ops


def test_path_resolution_needs_a_verified_principal(orch, sandbox):
    """The policy door refuses name strings, None and agents before any path is looked at."""
    (sandbox.unity / "G" / "Assets").mkdir(parents=True)
    for who in ("Vidhya", None, orch.agent_principal("qa_engineer")):
        with pytest.raises(Exception) as e:
            orch.policy.resolve_path(who, "unity", str(sandbox.unity / "G"), must_be="dir")
        assert type(e.value).__name__ in ("AuthenticationError", "PermissionDenied")
