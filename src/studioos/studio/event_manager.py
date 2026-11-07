"""In-process publish/subscribe. Handler failures are logged and never break the publisher."""
from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from ..core.database import utcnow_iso

log = logging.getLogger("studioos.events")


@dataclass
class Event:
    name: str
    payload: dict[str, Any] = field(default_factory=dict)
    at: str = field(default_factory=utcnow_iso)


class EventManager:
    def __init__(self, history: int = 500):
        self._handlers: dict[str, list[Callable[[Event], None]]] = {}
        self._recent: deque[Event] = deque(maxlen=history)

    def subscribe(self, name: str, handler: Callable[[Event], None]) -> None:
        """`name` is an exact event name or '*' for all events."""
        self._handlers.setdefault(name, []).append(handler)

    def publish(self, name: str, payload: dict[str, Any] | None = None) -> Event:
        event = Event(name, dict(payload or {}))
        self._recent.append(event)
        for handler in [*self._handlers.get(name, []), *self._handlers.get("*", [])]:
            try:
                handler(event)
            except Exception:  # noqa: BLE001 - isolation is the point
                log.exception("event handler failed", extra={"fields": {"event": name}})
        return event

    def recent(self, limit: int = 50, name: str | None = None) -> list[Event]:
        items = [e for e in self._recent if name is None or e.name == name]
        return items[-limit:]
