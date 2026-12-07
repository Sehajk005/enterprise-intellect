"""VectorRepository: chunks of one document in Pinecone (spec 2.1.3, TRD sections 5 and 6).

The namespace is never an argument. It is read from Postgres with the caller's ``Scope``: the
organization's ``active_kb_namespace`` for a knowledge-base query, or the ``documents`` row for
anything that names a document. A document id is checked against the Scope first (another org's
or another user's personal document looks like a missing one), and the stored namespace must
match the pattern expected for that Scope, so a corrupt row is never followed.

Upstream errors propagate: a Pinecone outage raises ``UpstreamUnavailableError`` and is never
turned into an empty match list. The repository never commits.
"""

import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.core.scope import Scope
from app.models.document import Document
from app.models.enums import DocScope
from app.models.organization import Organization
from app.models.user import User
from app.providers.vectors import IndexMatch, IndexRecord, MetadataValue, VectorIndex
from app.repositories.base import BaseRepository, ScopeMismatchError

logger = logging.getLogger("app.repositories.vectors")

MAX_TOP_K: Final = 100


def personal_namespace_for(org_id: uuid.UUID, user_id: uuid.UUID) -> str:
    """Pinecone namespace of one user's uploads (same dashed-uuid form as ``kb_namespace_for``)."""
    return f"org_{org_id}_user_{user_id}"


def _is_kb_namespace(org_id: uuid.UUID, namespace: str) -> bool:
    return re.fullmatch(rf"org_{org_id}_kb(_v[0-9]+)?", namespace) is not None


@dataclass(frozen=True, slots=True)
class ChunkVector:
    """One embedded chunk, as ingestion hands it over."""

    chunk_index: int
    values: Sequence[float]
    text: str
    page: int | None = None
    section: str | None = None


@dataclass(frozen=True, slots=True)
class VectorMatch:
    """One retrieved chunk, as retrieval receives it. ``score`` is the index's cosine score."""

    doc_id: uuid.UUID
    chunk_index: int
    score: float
    doc_version: int
    filename: str
    page: int | None
    section: str | None
    chunker_version: str
    embedding_model: str
    text: str


class _DocumentRows(BaseRepository[Document]):
    model = Document  # reuses the single tenant filter


class VectorRepository:
    def __init__(self, session: AsyncSession, index: VectorIndex, *, dimension: int) -> None:
        self._session = session
        self._index = index
        self._dimension = dimension

    async def upsert(
        self,
        scope: Scope,
        doc_id: uuid.UUID,
        chunks: Sequence[ChunkVector],
        *,
        chunker_version: str,
        embedding_model: str,
    ) -> int:
        BaseRepository._require_scope(scope)
        self._validate_chunks(chunks, chunker_version, embedding_model)
        if not chunks:
            return 0
        doc = await self._document_for(scope, doc_id)
        records = [
            IndexRecord(
                id=f"{doc.id}#{c.chunk_index}",
                values=c.values,
                metadata=self._metadata(doc, c, chunker_version, embedding_model),
            )
            for c in chunks
        ]
        await self._index.upsert(doc.namespace, records)
        return len(records)

    async def query(
        self,
        scope: Scope,
        vector: Sequence[float],
        top_k: int,
        doc_id: uuid.UUID | None = None,
    ) -> list[VectorMatch]:
        BaseRepository._require_scope(scope)
        if len(vector) != self._dimension:
            raise ValueError(f"query vector must have {self._dimension} values")
        if not 1 <= top_k <= MAX_TOP_K:
            raise ValueError(f"top_k must be between 1 and {MAX_TOP_K}")
        if doc_id is None:  # Section 1: the organization's knowledge base
            namespace = await self._kb_namespace(scope)
            flt = None
        else:  # Section 2: one document, in the namespace its row names
            doc = await self._document_for(scope, doc_id)
            namespace = doc.namespace
            flt = {"doc_id": {"$eq": str(doc.id)}}
        matches = await self._index.query(namespace, vector, top_k, flt)
        parsed = (self._to_match(m) for m in matches)
        return [m for m in parsed if m is not None]

    async def delete_document(self, scope: Scope, doc_id: uuid.UUID) -> int:
        BaseRepository._require_scope(scope)
        doc = await self._document_for(scope, doc_id)
        return await self._index.delete_by_prefix(doc.namespace, f"{doc.id}#")

    async def delete_organization_namespaces(self, scope: Scope) -> list[str]:
        """Delete every namespace of the caller's organization: its knowledge base and each
        user's personal one. Org-wide maintenance, used only by the seed's ``--reset``.

        The names are read from Postgres for ``scope.organization_id`` only, and every one is
        checked against the organization's patterns before the first delete, so a corrupt row
        raises ``ScopeMismatchError`` and nothing is deleted. Returns the namespaces that
        existed. Upstream errors propagate.
        """
        BaseRepository._require_scope(scope)
        org = scope.organization_id
        candidates: set[str] = {f"org_{org}_kb"}
        active = await self._session.scalar(
            select(Organization.active_kb_namespace).where(Organization.id == org)
        )
        if active is not None:
            candidates.add(active)
        user_ids = await self._session.scalars(select(User.id).where(User.organization_id == org))
        candidates.update(personal_namespace_for(org, user_id) for user_id in user_ids)
        doc_namespaces = await self._session.scalars(
            select(Document.namespace).where(Document.organization_id == org).distinct()
        )
        candidates.update(doc_namespaces)
        personal = re.compile(
            rf"org_{org}_user_[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}"
        )
        names = sorted(candidates)
        for name in names:
            if not (_is_kb_namespace(org, name) or personal.fullmatch(name)):
                raise ScopeMismatchError("namespace does not belong to the organization")
        deleted: list[str] = []
        for name in names:
            if await self._index.delete_namespace(name):
                deleted.append(name)
        return deleted

    # -- lookups ----------------------------------------------------------------------------
    async def _document_for(self, scope: Scope, doc_id: uuid.UUID) -> Document:
        row = await _DocumentRows(self._session).get(scope, doc_id)  # organization filter
        if row is None:
            raise NotFoundError()
        if row.scope == DocScope.PERSONAL.value:
            if row.owner_user_id != scope.user_id:
                raise NotFoundError()  # same error as a missing document: nothing is revealed
            expected = personal_namespace_for(scope.organization_id, scope.user_id)
            ok = row.namespace == expected
        else:
            ok = _is_kb_namespace(scope.organization_id, row.namespace)
        if not ok:
            raise ScopeMismatchError("document namespace does not match its scope")
        return row

    async def _kb_namespace(self, scope: Scope) -> str:
        statement = select(Organization.active_kb_namespace).where(
            Organization.id == scope.organization_id
        )
        namespace = (await self._session.execute(statement)).scalar_one_or_none()
        if namespace is None:
            raise NotFoundError()
        if not _is_kb_namespace(scope.organization_id, namespace):
            raise ScopeMismatchError("active knowledge-base namespace does not match its scope")
        return namespace

    # -- shapes -----------------------------------------------------------------------------
    def _validate_chunks(
        self, chunks: Sequence[ChunkVector], chunker_version: str, embedding_model: str
    ) -> None:
        if not chunker_version or not embedding_model:
            raise ValueError("chunker_version and embedding_model must be non-empty")
        seen: set[int] = set()
        for c in chunks:
            if c.chunk_index < 0 or c.chunk_index in seen:
                raise ValueError("chunk_index must be unique and >= 0")
            seen.add(c.chunk_index)
            if len(c.values) != self._dimension:
                raise ValueError(f"chunk vector must have {self._dimension} values")
            if c.page is not None and c.page < 1:
                raise ValueError("page must be None or >= 1")

    @staticmethod
    def _metadata(
        doc: Document, chunk: ChunkVector, chunker_version: str, embedding_model: str
    ) -> dict[str, MetadataValue]:
        metadata: dict[str, MetadataValue] = {
            "doc_id": str(doc.id),
            "doc_version": doc.version,
            "filename": doc.filename,
            "chunk_index": chunk.chunk_index,
            "chunker_version": chunker_version,
            "embedding_model": embedding_model,
            "text": chunk.text,
        }
        # Pinecone rejects null metadata, so absent values are left out.
        if chunk.page is not None:
            metadata["page"] = chunk.page
        if chunk.section is not None:
            metadata["section"] = chunk.section
        return metadata

    @staticmethod
    def _to_match(match: IndexMatch) -> VectorMatch | None:
        md: Any = match.metadata
        try:
            page = md.get("page")
            section = md.get("section")
            return VectorMatch(
                doc_id=uuid.UUID(str(md["doc_id"])),
                chunk_index=int(md["chunk_index"]),  # Pinecone returns numbers as floats
                score=match.score,
                doc_version=int(md["doc_version"]),
                filename=str(md["filename"]),
                page=None if page is None else int(page),
                section=None if section is None else str(section),
                chunker_version=str(md["chunker_version"]),
                embedding_model=str(md["embedding_model"]),
                text=str(md["text"]),
            )
        except (KeyError, TypeError, ValueError):
            # The id only: the metadata may hold chunk text, which is never logged.
            logger.warning("skipping a match with missing or malformed metadata: %s", match.id)
            return None
