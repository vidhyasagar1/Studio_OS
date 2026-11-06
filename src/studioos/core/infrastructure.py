"""Explicit trusted-infrastructure access to a service.

In-process components (scheduler, runtime, workflow engine, insights ...) legitimately read data across projects. Instead of letting
`principal=None` mean "unrestricted", they receive a view of the service whose read methods are called with a freshly minted,
verified SYSTEM principal named after the component (`system:<component>`). A caller that passes no principal at all is an
anonymous caller and only reaches legacy `open` projects.
"""
from __future__ import annotations

import inspect
import re
from typing import Any, Iterable

from .exceptions import ValidationFailed

_COMPONENT = re.compile(r"[a-z][a-z0-9_]{1,63}")


class InfrastructureView:
    def __init__(self, manager: Any, component: str, reads: Iterable[str], identity: Any):
        component = (component or "").lower()
        if not _COMPONENT.fullmatch(component):
            raise ValidationFailed("invalid component name")
        self._manager, self._component, self._reads, self._identity = manager, component, frozenset(reads), identity

    def __getattr__(self, name: str):
        attr = getattr(self._manager, name)
        if name not in self._reads:
            return attr
        accepts = "principal" in inspect.signature(attr).parameters

        def call(*args, **kwargs):
            if accepts:
                kwargs.setdefault("principal", self._identity.issue_system(self._component))
            return attr(*args, **kwargs)
        return call
