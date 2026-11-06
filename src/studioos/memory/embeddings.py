"""Optional semantic retrieval interface. NOT implemented and NOT a dependency.

A future provider can implement `EmbeddingProvider` and be passed to `MemoryManager(semantic=...)`. Until then
`semantic_search` raises `ProviderDisabled` with an honest status. No vector database is used or required;
keyword retrieval uses SQLite FTS5.
"""
from __future__ import annotations

from typing import Protocol, Sequence, runtime_checkable

from ..core.models import ProviderStatus


@runtime_checkable
class EmbeddingProvider(Protocol):
    name: str

    def status(self) -> ProviderStatus: ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class NullEmbeddingProvider:
    name = "none"

    def status(self) -> ProviderStatus:
        return ProviderStatus.NOT_CONFIGURED

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        from ..core.exceptions import ProviderDisabled
        raise ProviderDisabled("no embedding provider is configured; semantic retrieval is unavailable")
