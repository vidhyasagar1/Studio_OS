"""Filesystem allowlist for every user-supplied path (dashboard inputs, CLI arguments).

A path is accepted only if, after resolving symlinks/junctions, it lies inside a configured root for
that purpose, and (for files) matches the expected type and size. Relative paths, `..` segments,
UNC/device paths, alternate data streams and NUL bytes are rejected outright.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable, Optional

from .exceptions import PermissionDenied, ValidationFailed

KINDS = ("unity", "import", "evidence")
_DEVICE = re.compile(r"^(\\\\[?.]\\|//[?.]/)")


class FileAccessPolicy:
    def __init__(self, unity_roots: Iterable[Path] = (), import_roots: Iterable[Path] = (),
                 evidence_roots: Iterable[Path] = (), unity_project_path: Optional[Path] = None):
        unity = [Path(p) for p in unity_roots] + ([Path(unity_project_path)] if unity_project_path else [])
        self._roots = {
            "unity": unity,
            "import": [Path(p) for p in import_roots],
            "evidence": [Path(p) for p in evidence_roots] + unity,   # build logs/test results live with the project
        }

    @classmethod
    def from_settings(cls, s) -> "FileAccessPolicy":
        return cls(s.unity_roots, s.import_roots, s.evidence_roots, s.unity_project_path)

    def roots(self, kind: str) -> list[Path]:
        if kind not in KINDS:
            raise ValidationFailed(f"unknown path purpose '{kind}'")
        return list(self._roots[kind])

    @staticmethod
    def _check_raw(raw: object) -> str:
        if not isinstance(raw, (str, Path)):
            raise ValidationFailed("a path is required")
        s = str(raw).strip()
        if not s or len(s) > 1024:
            raise ValidationFailed("path is empty or too long")
        if "\x00" in s:
            raise ValidationFailed("path contains a NUL byte")
        if _DEVICE.match(s) or s.startswith(("\\\\", "//")):
            raise PermissionDenied("UNC, network and device paths are not allowed")
        if ":" in s[2:] or (len(s) > 1 and s[1] == ":" and not s[0].isalpha()):
            raise PermissionDenied("alternate data streams / malformed drive syntax are not allowed")
        if ".." in re.split(r"[\\/]+", s):
            raise PermissionDenied("path traversal ('..') is not allowed")
        return s

    def resolve(self, kind: str, raw: object, *, must_be: str = "file", suffixes: Optional[set[str]] = None,
                max_bytes: Optional[int] = None, non_empty: bool = False) -> Path:
        s = self._check_raw(raw)
        p = Path(s).expanduser()
        if not p.is_absolute():
            raise PermissionDenied("use an absolute path inside an allowed folder")
        try:
            real = p.resolve(strict=False)              # follows symlinks/junctions of existing parts
        except (OSError, RuntimeError):
            raise ValidationFailed("path cannot be resolved") from None
        roots = []
        for r in self.roots(kind):
            try:
                roots.append(Path(r).resolve())
            except (OSError, RuntimeError):
                continue
        # Containment is decided BEFORE existence so paths outside the allowed folders all get the same
        # answer (no file-existence oracle for the rest of the disk).
        if not any(real == r or r in real.parents for r in roots):
            allowed = ", ".join(str(r) for r in roots) or "(none configured)"
            raise PermissionDenied(f"path is outside the allowed folders for {kind}: {allowed}")
        if not real.exists():
            raise ValidationFailed("path does not exist")
        if must_be == "dir":
            if not real.is_dir():
                raise ValidationFailed("expected a directory")
            return real
        if not real.is_file():
            raise ValidationFailed("expected a regular file")
        if suffixes and real.suffix.lower() not in suffixes:
            raise ValidationFailed(f"file type {real.suffix or '(none)'} not allowed; expected {sorted(suffixes)}")
        size = real.stat().st_size
        if non_empty and size == 0:
            raise ValidationFailed("file is empty")
        if max_bytes is not None and size > max_bytes:
            raise ValidationFailed(f"file too large ({size} bytes; limit {max_bytes})")
        return real
