"""Knowledge-base retrieval (FR-3.2-03). Never logs the query or any chunk text.

Embeds the query with the query instruction, queries the caller's organization KB namespace (derived
from the ``Scope`` by ``VectorRepository``, never a parameter) and drops every match whose document
is not a ``ready`` KB document of the caller's organization in Postgres. Errors propagate: an outage
must never look like "no matches".
"""

import logging
import uuid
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
        self,
        scope: Scope,
        query: str,
        *,
        usage: UsageRecorder,
        doc_id: uuid.UUID | None = None,
    ) -> list[VectorMatch]:
        """Section 1 (``doc_id`` None): the KB. Section 2: only the caller's own document
        ``doc_id``, taken from the chat row by the caller, never from a request."""
        vector = await self._embeddings.embed_query(query, usage=usage)
        if doc_id is None:
            matches = await self._vectors.query(scope, vector, self._top_k)
            doc_scope, event = DocScope.KB, "kb retrieval"
        else:
            matches = await self._vectors.query(scope, vector, self._top_k, doc_id=doc_id)
            doc_scope, event = DocScope.PERSONAL, "document retrieval"
        kept: list[VectorMatch] = []
        if matches:
            ready = await self._documents.ready_ids(
                scope, {m.doc_id for m in matches}, doc_scope=doc_scope
            )
            kept = sorted(
                (
                    m
                    for m in matches
                    if m.doc_id in ready and (doc_id is None or m.doc_id == doc_id)
                ),
                key=lambda m: m.score,
                reverse=True,
            )
        logger.info(
            event,
            extra={
                "top_k": self._top_k,
                "returned": len(matches),
                "dropped_not_ready": len(matches) - len(kept),
                "kept": len(kept),
                "top_score": kept[0].score if kept else None,
            },
        )
        return kept
