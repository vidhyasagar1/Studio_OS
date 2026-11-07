"""Git credentials never leave GitInspector, appear in logs, or in error messages."""
import logging
import subprocess

import pytest

from studioos.core.exceptions import PermissionDenied, ValidationFailed
from studioos.integrations.git import GitInspector, redact_git

SECRETS = ["ghp_abcdefghijklmnopqrstuvwxyz0123456789", "github_pat_11ABCDEFG0123456789_abcdefghijklmnop",
           "glpat-abcdefghijklmnopqrstuv", "s3cretPassw0rd", "hunter2hunter2"]


@pytest.mark.parametrize("raw,secret", [
    ("origin\thttps://octocat:ghp_abcdefghijklmnopqrstuvwxyz0123456789@github.com/o/r.git (fetch)", "ghp_"),
    ("https://x-access-token:abc123SECRET@github.com/o/r.git", "abc123SECRET"),
    ("https://oauth2:glpat-abcdefghijklmnopqrstuv@gitlab.com/o/r.git", "glpat-"),
    ("https://s3cretPassw0rd@example.com/r.git", "s3cretPassw0rd"),
    ("https://user:p%40ss@host.example/r.git", "p%40ss"),
    ("ftp://bob:hunter2hunter2@files.example/r", "hunter2hunter2"),
    ("fatal: unable to access 'https://u:tok3n@github.com/o/r.git/': Could not resolve host", "tok3n"),
    ("token=github_pat_11ABCDEFG0123456789_abcdefghijklmnop", "github_pat_"),
    ("password: hunter2hunter2", "hunter2hunter2"),
])
def test_redact_git_removes_credentials(raw, secret):
    out = redact_git(raw)
    assert secret not in out and "[REDACTED]" in out


def test_redact_git_keeps_harmless_urls_and_ssh_remotes():
    assert redact_git("origin\thttps://github.com/o/r.git (fetch)") == "origin\thttps://github.com/o/r.git (fetch)"
    assert redact_git("origin\tgit@github.com:o/r.git (push)") == "origin\tgit@github.com:o/r.git (push)"
    assert redact_git("8250b55 Initial commit") == "8250b55 Initial commit"


@pytest.fixture
def repo(tmp_path):
    def git(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-b", "develop")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "T")
    (tmp_path / "a.txt").write_text("x")
    git("add", "a.txt")
    git("commit", "-m", "first")
    git("remote", "add", "origin", "https://octocat:ghp_abcdefghijklmnopqrstuvwxyz0123456789@github.com/o/r.git")
    git("remote", "add", "mirror", "https://deploy:s3cretPassw0rd@example.com/mirror.git")
    return tmp_path


def test_real_repo_remote_output_is_redacted(repo):
    g = GitInspector(repo)
    raw = subprocess.run(["git", "remote", "-v"], cwd=repo, capture_output=True, text=True).stdout
    assert "ghp_" in raw and "s3cretPassw0rd" in raw                     # proves the fixture really contains secrets
    out = g.run_readonly("remote", "-v")
    for s in SECRETS:
        assert s not in out
    remotes = dict(g.remotes())
    assert remotes["origin"] == "https://[REDACTED]@github.com/o/r.git"
    assert remotes["mirror"] == "https://[REDACTED]@example.com/mirror.git"
    assert g.current_branch() == "develop" and g.status_summary()["total"] == 0
    assert g.recent_commits(3)[0].endswith("first")


def test_credentials_never_reach_logs_or_error_messages(repo, caplog):
    g = GitInspector(repo)
    with caplog.at_level(logging.DEBUG, logger="studioos"):
        g.run_readonly("remote", "-v")
        g.remotes()
        g.status_summary()
    for s in SECRETS:
        assert s not in caplog.text
    # failures mention neither secrets nor raw URLs with credentials
    subprocess.run(["git", "remote", "set-url", "origin",
                    "https://octocat:ghp_abcdefghijklmnopqrstuvwxyz0123456789@github.com/o/r.git"], cwd=repo, check=True)
    broken = GitInspector(repo, git_binary="git")
    with pytest.raises(ValidationFailed) as e:
        broken._run(("fetch", "--bogus-flag"))                           # internal call: forces a git error message
    assert not any(s in str(e.value) for s in SECRETS)


def test_allowlist_validation_timeouts_and_shell_are_preserved(repo, monkeypatch):
    g = GitInspector(repo)
    for bad in (("push", "origin", "main"), ("fetch",), ("config", "--get", "remote.origin.url"),
                ("remote", "get-url", "origin"), ("remote", "-v", "--verbose"), ("status", "--porcelain", "x"),
                ("log", "--output=pwn.txt"), ("log", "--oneline", "-p"), ("diff", "--stat", "--output=x"), ()):
        with pytest.raises(PermissionDenied):
            g.run_readonly(*bad)
    seen = {}
    real_run = subprocess.run

    def spy(argv, **kw):
        seen.update(argv=argv, **kw)
        return real_run(argv, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    g.run_readonly("status", "--porcelain")
    assert seen["shell"] is False and isinstance(seen["argv"], list) and seen["timeout"] == g.timeout
    assert seen["argv"][:5] == ["git", "--no-pager", "--no-optional-locks", "-c", "core.fsmonitor=false"]
    assert set(seen["env"]) <= {"PATH", "SYSTEMROOT", "HOME", "USERPROFILE", "TEMP", "GIT_TERMINAL_PROMPT"}
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"                     # never blocks on a credential prompt
    assert not (repo / "pwn.txt").exists()


def test_timeout_is_enforced_and_redacted(repo):
    g = GitInspector(repo, timeout=0.000001)
    with pytest.raises(ValidationFailed, match="timed out|unavailable"):
        g.run_readonly("status", "--porcelain")
