"""EmbeddingProvider interface (FR-2.1-02)."""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from app.core.usage import UsageRecorder


class EmbeddingResponseError(RuntimeError):
    """The provider returned the wrong number of vectors or a vector of the wrong length."""


@runtime_checkable
class EmbeddingProvider(Protocol):
    @property
    def model(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    async def embed_documents(
        self, texts: Sequence[str], *, usage: UsageRecorder
    ) -> list[list[float]]: ...

    async def embed_query(self, text: str, *, usage: UsageRecorder) -> list[float]: ...
