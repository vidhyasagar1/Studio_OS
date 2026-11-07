"""Correlation ids: one id ties together every audit event produced by a single user action or request."""
from __future__ import annotations

import contextlib
import secrets
from contextvars import ContextVar
from typing import Iterator, Optional

_current: ContextVar[str] = ContextVar("studioos_correlation_id", default="")


def current() -> str:
    return _current.get()


def new_id() -> str:
    return secrets.token_hex(8)


@contextlib.contextmanager
def scope(correlation_id: Optional[str] = None) -> Iterator[str]:
    """Run a block under one correlation id (a fresh one unless given; nested scopes reuse the outer id)."""
    existing = _current.get()
    cid = correlation_id or existing or new_id()
    token = _current.set(cid)
    try:
        yield cid
    finally:
        _current.reset(token)
