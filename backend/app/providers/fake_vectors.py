"""In-memory ``VectorIndex`` fake (spec 2.1.3, moved here by spec 2.1.5).

Namespace-aware, cosine ranking, ``$eq`` filter, delete by ID prefix. Rejects the things Pinecone
rejects (null metadata, an empty prefix, a wrong vector length) and records every call, so tests
can assert which namespace and filter a repository chose, and that a refused request made no call.
Selected by ``PROVIDERS=fake`` (see ``app/providers/__init__.py``); never used in production.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Self

from app.core.config import Settings
from app.providers.vectors import IndexMatch, IndexRecord, IndexStats, VectorIndexSetupError


@dataclass(frozen=True, slots=True)
class Call:
    op: str
    namespace: str | None
    top_k: int | None = None
    filter: Mapping[str, Any] | None = None
    prefix: str | None = None
    count: int | None = None


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


class InMemoryVectorIndex:
    def __init__(self, dimension: int = 3072) -> None:
        self.dimension = dimension
        self.namespaces: dict[str, dict[str, IndexRecord]] = {}
        self.calls: list[Call] = []
        self.fail_with: BaseException | None = None
        self.closed = 0
        self.index_exists = False

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(dimension=settings.embedding_dim)

    # -- helpers for assertions -------------------------------------------------------------
    def ids(self, namespace: str) -> set[str]:
        return set(self.namespaces.get(namespace, {}))

    def calls_of(self, op: str) -> list[Call]:
        return [c for c in self.calls if c.op == op]

    def snapshot(self) -> dict[str, dict[str, IndexRecord]]:
        return {ns: dict(records) for ns, records in self.namespaces.items()}

    def _maybe_fail(self) -> None:
        if self.fail_with is not None:
            raise self.fail_with

    # -- VectorIndex ------------------------------------------------------------------------
    async def upsert(self, namespace: str, records: Sequence[IndexRecord]) -> None:
        self.calls.append(Call("upsert", namespace, count=len(records)))
        self._maybe_fail()
        for record in records:
            if len(record.values) != self.dimension:
                raise ValueError("vector dimension does not match the index")
            for key, value in record.metadata.items():
                if value is None:
                    raise ValueError(f"null metadata value for {key!r}")
        bucket = self.namespaces.setdefault(namespace, {})
        for record in records:
            bucket[record.id] = record

    async def query(
        self,
        namespace: str,
        vector: Sequence[float],
        top_k: int,
        filter: Mapping[str, Any] | None = None,
    ) -> list[IndexMatch]:
        self.calls.append(Call("query", namespace, top_k=top_k, filter=filter))
        self._maybe_fail()
        if len(vector) != self.dimension:
            raise ValueError("vector dimension does not match the index")
        found: list[IndexMatch] = []
        for record in self.namespaces.get(namespace, {}).values():
            if not self._matches(record, filter):
                continue
            found.append(
                IndexMatch(
                    id=record.id,
                    score=_cosine(vector, record.values),
                    metadata=dict(record.metadata),
                )
            )
        found.sort(key=lambda m: m.score, reverse=True)
        return found[:top_k]

    @staticmethod
    def _matches(record: IndexRecord, flt: Mapping[str, Any] | None) -> bool:
        if not flt:
            return True
        for key, condition in flt.items():
            if not (isinstance(condition, Mapping) and set(condition) == {"$eq"}):
                raise NotImplementedError("the fake supports only {field: {'$eq': value}}")
            if record.metadata.get(key) != condition["$eq"]:
                return False
        return True

    async def delete_by_prefix(self, namespace: str, prefix: str) -> int:
        self.calls.append(Call("delete", namespace, prefix=prefix))
        self._maybe_fail()
        if not prefix:
            raise ValueError("an empty prefix would match the whole namespace")
        bucket = self.namespaces.get(namespace, {})
        doomed = [i for i in bucket if i.startswith(prefix)]
        for record_id in doomed:
            del bucket[record_id]
        return len(doomed)

    async def describe_index_stats(self) -> IndexStats:
        self.calls.append(Call("describe_index_stats", None))
        self._maybe_fail()
        total = sum(len(records) for records in self.namespaces.values())
        return IndexStats(dimension=self.dimension, total_vector_count=total)

    async def ensure_index(self, *, dimension: int, metric: str, cloud: str, region: str) -> bool:
        self.calls.append(Call("ensure_index", None))
        self._maybe_fail()
        if dimension != self.dimension or metric != "cosine":
            raise VectorIndexSetupError(
                f"fake index has dimension {self.dimension} and metric cosine; "
                f"expected {dimension} and {metric}"
            )
        created = not self.index_exists
        self.index_exists = True
        return created

    async def delete_namespace(self, namespace: str) -> bool:
        self.calls.append(Call("delete_namespace", namespace))
        self._maybe_fail()
        if not namespace:
            raise ValueError("a namespace name is required")
        return self.namespaces.pop(namespace, None) is not None

    async def aclose(self) -> None:
        self.closed += 1
