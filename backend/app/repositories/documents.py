"""Document repository (Backend Schema section 3). Never commits; ``get_db`` owns the transaction."""

import re
import uuid
from collections.abc import Collection, Sequence
from datetime import date
from typing import Any, Final, NamedTuple, cast

from sqlalchemy import ColumnElement, CursorResult, and_, delete, func, or_, select, text, update

from app.core.errors import NotFoundError
from app.core.scope import Scope
from app.models.document import Document
from app.models.enums import DocScope, DocStatus, UserRole
from app.models.organization import Organization
from app.models.user import User
from app.repositories.base import BaseRepository, ScopeMismatchError
from app.repositories.vectors import personal_namespace_for


def _is_kb_namespace(org_id: uuid.UUID, namespace: str) -> bool:
    return re.fullmatch(rf"org_{org_id}_kb(_v[0-9]+)?", namespace) is not None


# A superseded or deleting row never counts as a duplicate (spec 2.4.4).
ACTIVE_FOR_DUPLICATES: Final = (
    DocStatus.PENDING,
    DocStatus.PROCESSING,
    DocStatus.READY,
    DocStatus.FAILED,
)


IN_FLIGHT: Final = (DocStatus.PENDING, DocStatus.PROCESSING)
# Rows a newer version replaces. pending/processing/deleting are never touched (spec 2.4.5).
SUPERSEDABLE: Final = (DocStatus.READY, DocStatus.FAILED)

# Newer versions a personal delete removes together with the requested one (never `ready`).
NEWER_REMOVED_WITH_PERSONAL_DELETE: Final = (
    DocStatus.PENDING,
    DocStatus.PROCESSING,
    DocStatus.FAILED,
    DocStatus.DELETING,
)


def _values(statuses: Sequence[DocStatus]) -> list[str]:
    return [status.value for status in statuses]


# The admin list never shows superseded (V3 history) or deleting rows.
LISTED_FOR_ADMIN: Final = (
    DocStatus.PENDING,
    DocStatus.PROCESSING,
    DocStatus.READY,
    DocStatus.FAILED,
)


class KbListRow(NamedTuple):
    document: Document
    uploaded_by_email: str | None


class KbListPage(NamedTuple):
    rows: list[KbListRow]
    total: int


def _like_pattern(term: str) -> str:
    """Substring pattern for ``ILIKE ... ESCAPE '\\'`` with ``\\``, ``%`` and ``_`` literal."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class VersionGroupState(NamedTuple):
    max_version: int  # highest version of the group in range, any status; 0 if none
    in_flight: Document | None  # newest pending/processing row of the group in range


class DuplicateMatches(NamedTuple):
    identical: Document | None  # newest active row in range with this content hash
    by_name: dict[str, Document]  # filename -> newest active row in range with that name


class DocumentOwner(NamedTuple):
    organization_id: uuid.UUID
    user_id: uuid.UUID  # documents.uploaded_by (= owner_user_id for personal rows)
    role: UserRole  # that user's current role, read from users


class DeletionTarget(NamedTuple):
    id: uuid.UUID
    version: int
    raw_path: str
    text_path: str | None
    filename: str


class InterruptedDocument(NamedTuple):
    id: uuid.UUID
    status: DocStatus  # pending | processing | deleting
    doc_scope: DocScope  # kb | personal
    organization_id: uuid.UUID
    user_id: uuid.UUID  # documents.uploaded_by (= owner_user_id for personal rows)
    role: UserRole  # that user's current role, read from users
    version_group_id: uuid.UUID | None = None
    version: int = 1


# Rows a killed process can leave behind (spec 2.4.9).
INTERRUPTED: Final = (DocStatus.PENDING, DocStatus.PROCESSING, DocStatus.DELETING)


class DocumentRepository(BaseRepository[Document]):
    model = Document

    async def _namespace(self, scope: Scope, doc_scope: DocScope) -> str:
        """Server-derived; no caller can supply one."""
        if doc_scope is DocScope.PERSONAL:
            return personal_namespace_for(scope.organization_id, scope.user_id)
        statement = select(Organization.active_kb_namespace).where(
            Organization.id == scope.organization_id
        )
        namespace = (await self._session.execute(statement)).scalar_one_or_none()
        if namespace is None:
            raise NotFoundError()
        if not _is_kb_namespace(scope.organization_id, namespace):
            raise ScopeMismatchError("active knowledge-base namespace does not match its scope")
        return namespace

    async def create_pending(
        self,
        scope: Scope,
        *,
        doc_scope: DocScope,
        filename: str,
        mime_type: str,
        size_bytes: int,
        content_hash: str,
        raw_path: str,
        category: str | None,
        effective_date: date | None,
        version_group_id: uuid.UUID | None = None,
        version: int = 1,
    ) -> Document:
        self._require_scope(scope)
        if version < 1 or (version != 1 and version_group_id is None):
            raise ValueError("version must be >= 1, and above 1 only within a version group")
        if version_group_id is not None:
            # A group can never span organizations, scopes or owners.
            exists = await self._session.scalar(
                select(Document.id)
                .where(
                    self._group_range(scope, doc_scope),
                    Document.version_group_id == version_group_id,
                )
                .limit(1)
            )
            if exists is None:
                raise ScopeMismatchError("version group is not in the caller's range")
        namespace = await self._namespace(scope, doc_scope)
        row = Document(
            organization_id=scope.organization_id,
            scope=doc_scope.value,
            owner_user_id=None if doc_scope is DocScope.KB else scope.user_id,
            uploaded_by=scope.user_id,
            filename=filename,
            mime_type=mime_type,
            size_bytes=size_bytes,
            content_hash=content_hash,
            category=category,
            effective_date=effective_date,
            version=version,
            version_group_id=version_group_id,
            status=DocStatus.PENDING.value,
            namespace=namespace,
            raw_path=raw_path,
        )
        return await self.add(scope, row)

    # -- duplicate check (spec 2.4.4) ----------------------------------------------------------
    def _group_range(self, scope: Scope, doc_scope: DocScope) -> ColumnElement[bool]:
        """Rows of one organization, scope and owner: derived from the Scope only, never a request."""
        owner = (
            Document.owner_user_id.is_(None)
            if doc_scope is DocScope.KB
            else Document.owner_user_id == scope.user_id
        )
        return and_(self._org_filter(scope), Document.scope == doc_scope.value, owner)

    def _dup_range(self, scope: Scope, doc_scope: DocScope) -> ColumnElement[bool]:
        """The rows a new upload is compared with."""
        return and_(
            self._group_range(scope, doc_scope),
            Document.status.in_(_values(ACTIVE_FOR_DUPLICATES)),
        )

    async def ready_ids(
        self, scope: Scope, doc_ids: Collection[uuid.UUID], *, doc_scope: DocScope
    ) -> set[uuid.UUID]:
        """The subset of ``doc_ids`` that are ``ready`` documents in the caller's range: the
        caller's organization, the given doc scope, and (for personal) the caller as owner. Ids of
        other organizations, other owners, the other doc scope or any non-ready status are left
        out, so a foreign or stale id looks like a non-ready one. Read-only, never commits."""
        self._require_scope(scope)
        if not doc_ids:
            return set()
        statement = select(Document.id).where(
            self._group_range(scope, doc_scope),
            Document.status == DocStatus.READY.value,
            Document.id.in_(list(doc_ids)),
        )
        return set((await self._session.scalars(statement)).all())

    async def get_personal(self, scope: Scope, doc_id: uuid.UUID) -> Document | None:
        """The caller's own personal document with this id, in any status. None when it is
        missing, another user's, another organization's or a KB document. Read-only, no lock,
        never commits."""
        self._require_scope(scope)
        statement = select(Document).where(
            self._group_range(scope, DocScope.PERSONAL), Document.id == doc_id
        )
        return (await self._session.execute(statement)).scalar_one_or_none()

    async def save_summary(
        self, scope: Scope, doc_id: uuid.UUID, *, summary: str, prompt_version: str
    ) -> bool:
        """Store the summary and its prompt version on the caller's own ``ready`` personal
        document. False when it did not apply (see ``_update_own_ready``). Never commits."""
        return await self._update_own_ready(
            scope, doc_id, summary=summary, summary_prompt_version=prompt_version
        )

    async def save_key_points(
        self, scope: Scope, doc_id: uuid.UUID, *, key_points: dict[str, Any], prompt_version: str
    ) -> bool:
        """Store the key points (Backend Schema section 5 shape) and their prompt version on the
        caller's own ``ready`` personal document. False when it did not apply (see
        ``_update_own_ready``). Never commits."""
        return await self._update_own_ready(
            scope, doc_id, key_points=key_points, key_points_prompt_version=prompt_version
        )

    async def _update_own_ready(self, scope: Scope, doc_id: uuid.UUID, **values: Any) -> bool:
        """One conditional UPDATE on the caller's own ``ready`` personal document. False when it
        did not apply (missing, another owner or organization, KB, or no longer ``ready``)."""
        self._require_scope(scope)
        statement = (
            update(Document)
            .where(
                self._group_range(scope, DocScope.PERSONAL),
                Document.id == doc_id,
                Document.status == DocStatus.READY.value,
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        await self._session.flush()
        return result.rowcount > 0

    async def has_ready(self, scope: Scope, *, doc_scope: DocScope) -> bool:
        """Whether the caller's range (organization, doc scope and, for personal, the caller as
        owner) holds at least one ``ready`` document. Read-only, never commits."""
        self._require_scope(scope)
        ready = select(Document.id).where(
            self._group_range(scope, doc_scope),
            Document.status == DocStatus.READY.value,
        )
        return bool(await self._session.scalar(select(ready.exists())))

    async def find_kb_by_content_hash(self, scope: Scope, content_hash: str) -> Document | None:
        """The newest knowledge-base row of the caller's organization with this content hash, in
        any status except ``deleting`` (superseded and failed rows count, unlike ``_dup_range``).
        Used by the seed script to recognise a file it already ingested. Never commits."""
        self._require_scope(scope)
        statement = (
            select(Document)
            .where(
                self._group_range(scope, DocScope.KB),
                Document.content_hash == content_hash,
                Document.status != DocStatus.DELETING.value,
            )
            .order_by(Document.version.desc(), Document.created_at.desc(), Document.id.desc())
            .limit(1)
        )
        return (await self._session.execute(statement)).scalar_one_or_none()

    async def version_group_state(
        self, scope: Scope, *, doc_scope: DocScope, version_group_id: uuid.UUID
    ) -> VersionGroupState:
        self._require_scope(scope)
        statement = (
            select(Document)
            .where(
                self._group_range(scope, doc_scope),
                Document.version_group_id == version_group_id,
            )
            .order_by(Document.version.desc())
        )
        rows = (await self._session.scalars(statement)).all()
        in_flight = next((r for r in rows if r.status in _values(IN_FLIGHT)), None)
        return VersionGroupState(rows[0].version if rows else 0, in_flight)

    async def supersede_older_versions(self, scope: Scope, doc_id: uuid.UUID) -> list[uuid.UUID]:
        """Mark older ready/failed versions of a ``ready`` document ``superseded``; return their ids.

        Group, scope, owner and organization come from the row read with ``scope``. Never commits:
        the job runs this in the same transaction as ``mark_ready`` (spec 2.4.5).
        """
        self._require_scope(scope)
        newest = (
            await self._session.execute(
                select(
                    Document.version_group_id,
                    Document.version,
                    Document.scope,
                    Document.owner_user_id,
                ).where(
                    self._visible(scope),
                    Document.id == doc_id,
                    Document.status == DocStatus.READY.value,
                )
            )
        ).one_or_none()
        if newest is None:
            return []
        group_id, version, doc_scope, owner = newest
        owner_filter = (
            Document.owner_user_id.is_(None) if owner is None else Document.owner_user_id == owner
        )
        statement = (
            update(Document)
            .where(
                self._org_filter(scope),
                Document.scope == doc_scope,
                owner_filter,
                Document.version_group_id == group_id,
                Document.version < version,
                Document.id != doc_id,
                Document.status.in_(_values(SUPERSEDABLE)),
            )
            .values(status=DocStatus.SUPERSEDED.value, superseded_by=doc_id)
            .returning(Document.id)
            .execution_options(synchronize_session=False)
        )
        ids = list((await self._session.execute(statement)).scalars())
        await self._session.flush()
        return sorted(ids)

    async def lock_duplicate_range(self, scope: Scope, *, doc_scope: DocScope) -> None:
        """Transaction-scoped advisory lock: makes check-then-insert atomic per range."""
        self._require_scope(scope)
        owner = "-" if doc_scope is DocScope.KB else str(scope.user_id)
        key = f"documents-dup:{scope.organization_id}:{doc_scope.value}:{owner}"
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}
        )

    async def find_duplicates(
        self,
        scope: Scope,
        *,
        doc_scope: DocScope,
        content_hash: str,
        filenames: Sequence[str],
    ) -> DuplicateMatches:
        self._require_scope(scope)
        statement = (
            select(Document)
            .where(
                self._dup_range(scope, doc_scope),
                or_(Document.content_hash == content_hash, Document.filename.in_(list(filenames))),
            )
            .order_by(Document.version.desc(), Document.created_at.desc(), Document.id.desc())
        )
        identical: Document | None = None
        by_name: dict[str, Document] = {}
        wanted = set(filenames)
        for row in (await self._session.scalars(statement)).all():
            if identical is None and row.content_hash == content_hash:
                identical = row
            if row.filename in wanted and row.filename not in by_name:
                by_name[row.filename] = row
        return DuplicateMatches(identical, by_name)

    async def taken_filenames(
        self, scope: Scope, *, doc_scope: DocScope, names: Sequence[str]
    ) -> set[str]:
        self._require_scope(scope)
        statement = select(Document.filename).where(
            self._dup_range(scope, doc_scope), Document.filename.in_(list(names))
        )
        return set((await self._session.scalars(statement)).all())

    def _visible(self, scope: Scope) -> ColumnElement[bool]:
        """Organization filter, plus: a personal document is visible to its owner only."""
        return and_(
            self._org_filter(scope),
            or_(Document.scope == DocScope.KB.value, Document.owner_user_id == scope.user_id),
        )

    # -- background ingestion job (spec 2.4.2) -------------------------------------------------
    async def get_job_owner(self, doc_id: uuid.UUID) -> DocumentOwner | None:
        """Background-job bootstrap only: a job receives just the document id (TRD section 6
        ``ingest_document(doc_id)``), so there is no token. The Scope is rebuilt from the row:
        its ``organization_id`` and ``uploaded_by``, joined to ``users`` on
        ``users.id = uploaded_by AND users.organization_id = documents.organization_id``.
        Must never be called from a request path.
        """
        statement = (
            select(Document.organization_id, Document.uploaded_by, User.role)
            .join(
                User,
                and_(
                    User.id == Document.uploaded_by,
                    User.organization_id == Document.organization_id,
                ),
            )
            .where(Document.id == doc_id)
        )
        row = (await self._session.execute(statement)).one_or_none()
        if row is None:
            return None
        return DocumentOwner(row[0], row[1], UserRole(row[2]))

    async def mark_processing(self, scope: Scope, doc_id: uuid.UUID) -> Document | None:
        """``pending`` -> ``processing`` in one conditional UPDATE; None when it did not apply."""
        statement = (
            update(Document)
            .where(
                self._visible(scope),
                Document.id == doc_id,
                Document.status == DocStatus.PENDING.value,
            )
            .values(status=DocStatus.PROCESSING.value)
            .returning(Document)
            .execution_options(synchronize_session=False)
        )
        row = (await self._session.execute(statement)).scalar_one_or_none()
        await self._session.flush()
        if row is not None:
            await self._session.refresh(row)
        return row

    async def is_processing(self, scope: Scope, doc_id: uuid.UUID, *, lock: bool = False) -> bool:
        statement = select(Document.status).where(self._visible(scope), Document.id == doc_id)
        if lock:
            # Held until the batch transaction commits, i.e. after the vector upsert returned:
            # a concurrent delete's status UPDATE waits, then its prefix cleanup sees this batch.
            statement = statement.with_for_update()
        status = (await self._session.execute(statement)).scalar_one_or_none()
        return status == DocStatus.PROCESSING.value

    async def record_extracted_text(
        self,
        scope: Scope,
        doc_id: uuid.UUID,
        *,
        text_path: str,
        page_count: int | None,
        token_count: int,
    ) -> bool:
        return await self._update_while_processing(
            scope,
            doc_id,
            text_path=text_path,
            page_count=page_count,
            token_count=token_count,
        )

    async def mark_ready(
        self,
        scope: Scope,
        doc_id: uuid.UUID,
        *,
        chunker_version: str,
        embedding_model: str,
        embedding_dim: int,
        chunk_count: int,
    ) -> bool:
        return await self._update_while_processing(
            scope,
            doc_id,
            status=DocStatus.READY.value,
            chunker_version=chunker_version,
            embedding_model=embedding_model,
            embedding_dim=embedding_dim,
            chunk_count=chunk_count,
        )

    async def mark_failed(self, scope: Scope, doc_id: uuid.UUID, *, error_message: str) -> bool:
        """``processing`` -> ``failed`` with a friendly message (spec 2.4.3); False if not applied."""
        return await self._update_while_processing(
            scope,
            doc_id,
            status=DocStatus.FAILED.value,
            error_message=error_message,
        )

    # -- startup recovery (spec 2.4.9) ---------------------------------------------------------
    async def list_interrupted(self) -> list[InterruptedDocument]:
        """Startup bootstrap only (spec 2.4.9): there is no token at startup, so the Scope of each
        row is rebuilt from the row, as ``get_job_owner`` does for a job. Must never be called
        from a request path or a job. Returns ids and owner info only: no filename, path or text.
        Ordered newest version first within a version group, so a resumed delete of the newest row
        also removes its older ``deleting`` versions (spec 2.4.9, CR-01).
        """
        statement = (
            select(
                Document.id,
                Document.status,
                Document.scope,
                Document.organization_id,
                Document.uploaded_by,
                User.role,
                Document.version_group_id,
                Document.version,
            )
            .join(
                User,
                and_(
                    User.id == Document.uploaded_by,
                    User.organization_id == Document.organization_id,
                ),
            )
            .where(Document.status.in_(_values(INTERRUPTED)))
            .order_by(Document.version.desc(), Document.created_at, Document.id)
        )
        rows = (await self._session.execute(statement)).all()
        return [
            InterruptedDocument(
                r[0], DocStatus(r[1]), DocScope(r[2]), r[3], r[4], UserRole(r[5]), r[6], r[7]
            )
            for r in rows
        ]

    async def mark_interrupted(
        self, scope: Scope, doc_id: uuid.UUID, *, error_message: str
    ) -> bool:
        """``pending``/``processing`` -> ``failed`` in one conditional UPDATE (the row stays locked
        until the transaction ends). False when it did not apply. Never commits. ``raw_path`` and
        ``text_path`` are kept: a retry re-runs from ``raw_path``."""
        self._require_scope(scope)
        statement = (
            update(Document)
            .where(
                self._visible(scope),
                Document.id == doc_id,
                Document.status.in_(_values(IN_FLIGHT)),
            )
            .values(status=DocStatus.FAILED.value, error_message=error_message)
            .execution_options(synchronize_session=False)
        )
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        await self._session.flush()
        return result.rowcount > 0

    # -- delete (spec 2.4.6) -------------------------------------------------------------------
    async def mark_deleting(
        self, scope: Scope, *, doc_scope: DocScope, doc_id: uuid.UUID
    ) -> list[DeletionTarget]:
        """Set the target (any status) and its older superseded versions to ``deleting``; for a
        personal document also its newer unfinished versions (a Replace in flight or failed).

        The rows are locked ``FOR UPDATE``: this waits for a job batch that holds the row lock
        until that batch's upsert commits. Nothing is written when the id is out of range
        (missing, another organization, another owner, or the wrong scope). Returns the rows to
        clean up, oldest version first, the requested row last. Never commits.
        """
        self._require_scope(scope)
        in_range = self._group_range(scope, doc_scope)
        read_target = select(Document.version_group_id, Document.version).where(
            in_range, Document.id == doc_id
        )
        if doc_scope is DocScope.KB:
            read_target = read_target.with_for_update()
        # Personal: no lock here (group and version never change); the newest-first lock is below.
        target = (await self._session.execute(read_target)).one_or_none()
        if target is None:
            return []
        group_id, version = target
        older_superseded = and_(
            Document.version_group_id == group_id,
            Document.version < version,
            Document.status.in_([DocStatus.SUPERSEDED.value, DocStatus.DELETING.value]),
        )
        selected: ColumnElement[bool] = or_(Document.id == doc_id, older_superseded)
        if doc_scope is DocScope.PERSONAL:
            # A Replace still in flight (or failed) is invisible to the user: remove it with the
            # document. Lock newest first, the order the ingestion job takes, so they never deadlock.
            newer_unfinished = and_(
                Document.version_group_id == group_id,
                Document.version > version,
                Document.status.in_(_values(NEWER_REMOVED_WITH_PERSONAL_DELETE)),
            )
            locked = (
                await self._session.execute(
                    select(Document.id)
                    .where(in_range, or_(Document.id == doc_id, newer_unfinished))
                    .order_by(Document.version.desc())
                    .with_for_update()
                )
            ).scalars()
            if doc_id not in set(locked):
                return []
            selected = or_(selected, newer_unfinished)
        statement = (
            update(Document)
            .where(in_range, selected)
            .values(status=DocStatus.DELETING.value)
            .returning(
                Document.id,
                Document.version,
                Document.raw_path,
                Document.text_path,
                Document.filename,
            )
            .execution_options(synchronize_session=False)
        )
        rows = (await self._session.execute(statement)).all()
        await self._session.flush()
        return sorted(
            (DeletionTarget(*row) for row in rows), key=lambda t: (t.id == doc_id, t.version)
        )

    async def delete_deleting(
        self, scope: Scope, *, doc_scope: DocScope, doc_id: uuid.UUID
    ) -> bool:
        """Delete a ``deleting`` row in range; the foreign keys null ``chats.document_id`` and
        ``superseded_by``. False when no such row exists. Never commits."""
        self._require_scope(scope)
        statement = (
            delete(Document)
            .where(
                self._group_range(scope, doc_scope),
                Document.id == doc_id,
                Document.status == DocStatus.DELETING.value,
            )
            .execution_options(synchronize_session=False)
        )
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        await self._session.flush()
        return result.rowcount > 0

    # -- admin list (spec 2.5.1) ---------------------------------------------------------------
    async def list_kb(
        self,
        scope: Scope,
        *,
        q: str | None,
        category: str | None,
        status: DocStatus | None,
        limit: int,
        offset: int,
    ) -> KbListPage:
        """The caller organization's KB documents, newest first, with the uploader's email.
        Read-only. Only pending/processing/ready/failed rows are ever listed."""
        self._require_scope(scope)
        if status is not None and status not in LISTED_FOR_ADMIN:
            raise ValueError("status is not listable")
        conditions: list[ColumnElement[bool]] = [
            self._group_range(scope, DocScope.KB),
            Document.status.in_([status.value] if status else _values(LISTED_FOR_ADMIN)),
        ]
        if category is not None:
            conditions.append(Document.category == category)
        if q:
            conditions.append(Document.filename.ilike(_like_pattern(q), escape="\\"))
        page = (
            select(Document, User.email)
            .outerjoin(
                User,
                and_(
                    User.id == Document.uploaded_by,
                    User.organization_id == Document.organization_id,
                ),
            )
            .where(*conditions)
            .order_by(Document.created_at.desc(), Document.id.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = [KbListRow(r[0], r[1]) for r in (await self._session.execute(page)).all()]
        count = select(func.count()).select_from(Document).where(*conditions)
        total = (await self._session.execute(count)).scalar_one()
        return KbListPage(rows, total)

    # -- retry (spec 2.4.7) --------------------------------------------------------------------
    async def get_for_update(
        self, scope: Scope, *, doc_scope: DocScope, doc_id: uuid.UUID
    ) -> Document | None:
        """The row in range, locked until the transaction ends. None when it is out of range
        (missing, another organization, another owner or the wrong scope). Never commits."""
        self._require_scope(scope)
        statement = (
            select(Document)
            .where(self._group_range(scope, doc_scope), Document.id == doc_id)
            .with_for_update()
        )
        return (await self._session.execute(statement)).scalar_one_or_none()

    async def reset_for_retry(
        self, scope: Scope, *, doc_scope: DocScope, doc_id: uuid.UUID
    ) -> Document | None:
        """``failed`` -> ``pending`` in one conditional UPDATE, clearing the old error and the
        extracted-text fields; ``raw_path`` is kept. None when it did not apply. Never commits."""
        self._require_scope(scope)
        statement = (
            update(Document)
            .where(
                self._group_range(scope, doc_scope),
                Document.id == doc_id,
                Document.status == DocStatus.FAILED.value,
            )
            .values(
                status=DocStatus.PENDING.value,
                error_message=None,
                text_path=None,
                page_count=None,
                token_count=None,
            )
            .returning(Document)
            .execution_options(synchronize_session=False)
        )
        row = (await self._session.execute(statement)).scalar_one_or_none()
        await self._session.flush()
        if row is not None:
            await self._session.refresh(row)
        return row

    async def _update_while_processing(
        self, scope: Scope, doc_id: uuid.UUID, **values: Any
    ) -> bool:
        statement = (
            update(Document)
            .where(
                self._visible(scope),
                Document.id == doc_id,
                Document.status == DocStatus.PROCESSING.value,
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        await self._session.flush()
        return result.rowcount > 0
