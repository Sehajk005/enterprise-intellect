"""Fake EmbeddingProvider for tests and offline work (spec 2.1.5, FR-2.1-08).

Vectors are deterministic feature hashes of the text: each lower-cased word goes to one slot,
chosen by sha256 (never the salted built-in ``hash()``), with a sign from the same digest; the
result is scaled to unit length. Similarity is therefore lexical: identical words give cosine 1.0,
disjoint words 0.0, shared words in between. No task instruction is applied, so a text embeds the
same as a document and as a query. Selected by ``PROVIDERS=fake``; never used in production.
"""

import hashlib
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Self

from app.core.config import Settings
from app.core.usage import UsageEvent, UsageRecorder
from app.models.enums import UsageKind

_TOKEN = re.compile(r"\w+")


def _slot(token: str, dimension: int) -> tuple[int, float]:
    digest = hashlib.sha256(token.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % dimension, 1.0 if digest[8] % 2 == 0 else -1.0


def fake_vector(text: str, dimension: int) -> list[float]:
    """Unit-length, never all-zero, identical in every process for the same text."""
    tokens = _TOKEN.findall(text.casefold()) or [text]
    values = [0.0] * dimension
    for token in tokens:
        index, sign = _slot(token, dimension)
        values[index] += sign
    if not any(values):  # signs cancelled out
        index, _ = _slot(text, dimension)
        values[index] = 1.0
    norm = math.sqrt(sum(x * x for x in values))
    return [x / norm for x in values]


@dataclass(frozen=True, slots=True)
class EmbedCall:
    kind: UsageKind
    count: int  # texts in this batch; the texts themselves are not stored


class FakeEmbeddingProvider:
    def __init__(
        self, *, model: str = "fake-embedding", dimension: int = 3072, batch_size: int = 100
    ) -> None:
        self._model = model
        self._dimension = dimension
        self._batch_size = batch_size
        self.calls: list[EmbedCall] = []
        self.fail_with: BaseException | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(
            model=settings.embedding_model,
            dimension=settings.embedding_dim,
            batch_size=settings.embedding_batch_size,
        )

    @property
    def model(self) -> str:
        return self._model

    @property
    def dimension(self) -> int:
        return self._dimension

    async def embed_documents(
        self, texts: Sequence[str], *, usage: UsageRecorder
    ) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = texts[start : start + self._batch_size]
            vectors.extend(await self._embed_batch(batch, UsageKind.EMBED_DOC, usage))
        return vectors

    async def embed_query(self, text: str, *, usage: UsageRecorder) -> list[float]:
        return (await self._embed_batch([text], UsageKind.EMBED_QUERY, usage))[0]

    async def _embed_batch(
        self, batch: Sequence[str], kind: UsageKind, usage: UsageRecorder
    ) -> list[list[float]]:
        self.calls.append(EmbedCall(kind, len(batch)))
        if self.fail_with is not None:
            raise self.fail_with
        vectors = [fake_vector(t, self._dimension) for t in batch]
        input_tokens = sum(math.ceil(len(t) / 4) for t in batch)
        await usage.record(UsageEvent(kind, self._model, input_tokens, 0, 0))
        return vectors
