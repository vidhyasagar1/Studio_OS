"""Read-only Git inspection through an allowlist; no shell, fixed argv, bounded output/time.

Mutating Git operations are intentionally NOT implemented here. Any future write path must go
through PolicyManager.check_git (protected branches need human approval).
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Optional

from ...core.exceptions import PermissionDenied, ValidationFailed
from ...core.logging_config import redact_secrets

log = logging.getLogger("studioos.git")
_URL_CREDS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@")
_SCP_TOKEN = re.compile(r"(?i)(x-access-token|oauth2|token)[:=][^\s@/]+")
_GH_TOKEN = re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_\-]{20,})\b")


def redact_git(text: str) -> str:
    """Strip credentials from URLs (https://user:token@host), token forms, and generic secrets."""
    text = _URL_CREDS.sub(r"\1[REDACTED]@", text)
    text = _GH_TOKEN.sub("[REDACTED]", text)
    text = _SCP_TOKEN.sub("[REDACTED]", text)
    return redact_secrets(text)

_ALLOWED = {
    ("status", "--porcelain"), ("branch", "--show-current"), ("rev-parse", "--is-inside-work-tree"),
    ("rev-parse", "--short", "HEAD"), ("remote", "-v"), ("diff", "--stat"),
}
MAX_OUTPUT = 200_000


class GitInspector:
    def __init__(self, repo_path: Path | str, timeout: float = 15.0, git_binary: str = "git"):
        self.repo = Path(repo_path).resolve()
        if not self.repo.is_dir():
            raise ValidationFailed(f"repository path not found: {repo_path}")
        self.timeout, self.git = timeout, git_binary

    def _run(self, args: tuple[str, ...]) -> str:
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "HOME", "USERPROFILE", "TEMP")}
        env["GIT_TERMINAL_PROMPT"] = "0"
        try:
            # fixed argv, shell=False; repo-level config that can execute code is neutralised
            p = subprocess.run([self.git, "--no-pager", "--no-optional-locks", "-c", "core.fsmonitor=false",
                                *args], cwd=self.repo, shell=False, capture_output=True,
                               text=True, timeout=self.timeout, env=env, encoding="utf-8", errors="replace")
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ValidationFailed(f"git unavailable or timed out: {redact_git(str(e))}") from e
        log.debug("git command executed", extra={"fields": {"argv": " ".join(args), "rc": p.returncode}})
        if p.returncode != 0:
            raise ValidationFailed(f"git {' '.join(args)} failed: {redact_git(p.stderr.strip())[:300]}")
        return redact_git(p.stdout[:MAX_OUTPUT])      # credentials never leave this class

    policy = None            # PolicyManager; with `principal` set, every command is decided centrally first
    principal = None

    def bind(self, policy, principal) -> "GitInspector":
        """Attach the central policy and the verified caller; returns self. Without it the read-only allowlist
        below is the only control (in-process infrastructure use)."""
        self.policy, self.principal = policy, principal
        return self

    def run_readonly(self, *args: str) -> str:
        if self.policy is not None:
            self.policy.enforce("git", "operate", principal=self.principal, resource=" ".join(args),
                                attrs={"args": list(args), "branch": ""})
        if tuple(args) not in _ALLOWED and not (args and args[0] == "log" and self._safe_log(args)):
            raise PermissionDenied(f"git command not allowed: {' '.join(args)}")
        return self._run(tuple(args))

    @staticmethod
    def _safe_log(args: tuple[str, ...]) -> bool:
        return all(a in ("log", "--oneline", "--no-color") or a.startswith("-n") or a.startswith("--max-count=")
                   for a in args)

    def remotes(self) -> list[tuple[str, str]]:
        """(name, url) pairs with any embedded credentials removed."""
        out = []
        for line in self.run_readonly("remote", "-v").splitlines():
            parts = line.split()
            if len(parts) >= 2 and (parts[0], parts[1]) not in out:
                out.append((parts[0], parts[1]))
        return out

    def is_repo(self) -> bool:
        try:
            return self.run_readonly("rev-parse", "--is-inside-work-tree").strip() == "true"
        except ValidationFailed:
            return False

    def current_branch(self) -> str:
        return self.run_readonly("branch", "--show-current").strip()

    def status_summary(self) -> dict[str, int]:
        lines = [l for l in self.run_readonly("status", "--porcelain").splitlines() if l.strip()]
        return {"untracked": sum(l.startswith("??") for l in lines),
                "modified": sum(not l.startswith("??") for l in lines), "total": len(lines)}

    def recent_commits(self, n: int = 10) -> list[str]:
        n = max(1, min(int(n), 100))
        return self.run_readonly("log", "--oneline", "--no-color", f"-n{n}").splitlines()

    def short_head(self) -> Optional[str]:
        try:
            return self.run_readonly("rev-parse", "--short", "HEAD").strip()
        except ValidationFailed:
            return None
