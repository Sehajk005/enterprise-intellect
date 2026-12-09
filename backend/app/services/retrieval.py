"""Knowledge-base retrieval (FR-3.2-03). Never logs the query or any chunk text.

Embeds the query with the query instruction, queries the caller's organization KB namespace (derived
from the ``Scope`` by ``VectorRepository``, never a parameter) and drops every match whose document
is not a ``ready`` KB document of the caller's organization in Postgres. Errors propagate: an outage
must never look like "no matches".
"""

import logging
from typing import Self

from app.core.config import Settings
from app.core.scope import Scope
from app.core.usage import UsageRecorder
from app.models.enums import DocScope
from app.providers.embeddings import EmbeddingProvider
from app.repositories.documents import DocumentRepository
from app.repositories.vectors import MAX_TOP_K, VectorMatch, VectorRepository

logger = logging.getLogger("app.services.retrieval")


class Retriever:
    def __init__(
        self,
        embeddings: EmbeddingProvider,
        vectors: VectorRepository,
        documents: DocumentRepository,
        *,
        top_k: int,
    ) -> None:
        if not 1 <= top_k <= MAX_TOP_K:
            raise ValueError(f"top_k must be between 1 and {MAX_TOP_K}")
        self._embeddings = embeddings
        self._vectors = vectors
        self._documents = documents
        self._top_k = top_k

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        embeddings: EmbeddingProvider,
        vectors: VectorRepository,
        documents: DocumentRepository,
    ) -> Self:
        return cls(embeddings, vectors, documents, top_k=settings.top_k)

    async def retrieve(
        self, scope: Scope, query: str, *, usage: UsageRecorder
    ) -> list[VectorMatch]:
        vector = await self._embeddings.embed_query(query, usage=usage)
        matches = await self._vectors.query(scope, vector, self._top_k)
        kept: list[VectorMatch] = []
        if matches:
            ready = await self._documents.ready_ids(
                scope, {m.doc_id for m in matches}, doc_scope=DocScope.KB
            )
            kept = sorted(
                (m for m in matches if m.doc_id in ready), key=lambda m: m.score, reverse=True
            )
        logger.info(
            "kb retrieval",
            extra={
                "top_k": self._top_k,
                "returned": len(matches),
                "dropped_not_ready": len(matches) - len(kept),
                "kept": len(kept),
                "top_score": kept[0].score if kept else None,
            },
        )
        return kept
