"""Low-level vector store interface and data shapes (spec 2.1.3, TRD sections 3 and 5).

``VectorIndex`` takes a raw namespace, so only ``VectorRepository`` may call its data methods;
the health route may call ``describe_index_stats``. No vendor SDK is imported here.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

MetadataValue = str | int | float | bool


@dataclass(frozen=True, slots=True)
class IndexRecord:
    id: str
    values: Sequence[float]
    metadata: Mapping[str, MetadataValue]  # never None values (Pinecone rejects them)


@dataclass(frozen=True, slots=True)
class IndexMatch:
    id: str
    score: float
    metadata: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class IndexStats:
    dimension: int | None
    total_vector_count: int


@runtime_checkable
class VectorIndex(Protocol):
    """Low-level vector store. Takes a raw namespace: only VectorRepository may call the data
    methods; the health route may call describe_index_stats."""

    async def upsert(self, namespace: str, records: Sequence[IndexRecord]) -> None: ...

    async def query(
        self,
        namespace: str,
        vector: Sequence[float],
        top_k: int,
        filter: Mapping[str, Any] | None = None,
    ) -> list[IndexMatch]: ...

    async def delete_by_prefix(self, namespace: str, prefix: str) -> int: ...

    async def describe_index_stats(self) -> IndexStats: ...

    async def aclose(self) -> None: ...
