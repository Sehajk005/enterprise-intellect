"""DELETE /admin/documents/{id} against a real database and the fakes (spec 2.4.6).

Plan tests H1-H15 and S1 with the eval cases of docs/plans/2.4.6-eval.md (EV id in each name or
comment). Fixtures and helpers follow test_replace_swap_db.py / test_ingestion_job_db.py (copied,
not imported). ``assert_deletes_targeted`` closes every test: each ``delete`` call the index saw
has the prefix ``<target id>#`` in the target's own namespace, and no other.
"""

import asyncio
import hashlib
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.deps import get_file_storage_dep
from app.core.errors import NotFoundError, UpstreamUnavailableError
from app.core.scope import Scope
from app.core.security import create_access_token, create_admin_token, hash_password
from app.ingestion.chunker_factory import get_chunker
from app.ingestion.file_validation import detect_type
from app.main import create_app
from app.models import Base, Chat, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.jobs import JobContext
from app.providers.storage import StorageError
from app.repositories.audit_log import AuditLogRepository
from app.repositories.documents import DocumentRepository
from app.repositories.usage_log import UsageLogRepository
from app.repositories.vectors import VectorMatch, VectorRepository
from app.services.document_delete import DeletionRepositories, DocumentDeletionService
from app.services.ingestion_job import IngestionPipeline, IngestOutcome, JobRepositories
from tests.fakes import TempDirFileStorage

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[2]
SEED = BACKEND / "seed_docs"
PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/admin/documents"
NOT_FOUND_MSG = "This item doesn't exist or you don't have access."
INTERNAL_MSG = "Something went wrong on our side. Please try again."
UPSTREAM_MSG = "The assistant is temporarily unavailable, please try again."
MARKER = "Zebra quartz policy marker 7731."
MARKER_NAME = "Secret_Name_Marker.txt"
CODE = "Code_of_Conduct.pdf"
REMOTE = "Remote_Work_Guidelines.txt"
V1 = (SEED / "HR_Leave_Policy_v1.pdf").read_bytes()
V2 = (SEED / "HR_Leave_Policy_v2.pdf").read_bytes()
POLICY = "Policy.pdf"


# -- test doubles ----------------------------------------------------------------------------------
class HookedIndex(InMemoryVectorIndex):
    def __init__(self, dimension: int = 3072) -> None:
        super().__init__(dimension)
        self.before_delete: Callable[[str, str], Awaitable[None]] | None = None

    async def delete_by_prefix(self, namespace: str, prefix: str) -> int:
        if self.before_delete is not None:
            await self.before_delete(namespace, prefix)
        return await super().delete_by_prefix(namespace, prefix)


class DelStorage(TempDirFileStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.fail_deletes = 0
        self.on_delete: Callable[[str], Awaitable[None]] | None = None
        self.deleted: list[str] = []

    async def delete(self, key: str) -> None:
        if self.on_delete is not None:
            await self.on_delete(key)
        if self.fail_deletes > 0:
            self.fail_deletes -= 1
            raise StorageError("simulated storage failure")
        self.deleted.append(key)
        await super().delete(key)


class _NoUsage:
    async def record(self, event: Any) -> None:
        return None


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    admin: User
    user: User
    user_v: User
    admin_b: User

    @property
    def scope_admin(self) -> Scope:
        return Scope(self.org_a.id, self.admin.id, UserRole.ADMIN)

    @property
    def scope_user(self) -> Scope:
        return Scope(self.org_a.id, self.user.id, UserRole.USER)

    @property
    def scope_v(self) -> Scope:
        return Scope(self.org_a.id, self.user_v.id, UserRole.USER)


@dataclass
class _Env:
    http: httpx.AsyncClient
    app: FastAPI
    sessions: async_sessionmaker[AsyncSession]
    seed: _Seed
    settings: Settings
    storage: DelStorage
    index: HookedIndex
    root: Path
    headers_a: dict[str, str]
    headers_b: dict[str, str]

    @property
    def kb_ns(self) -> str:
        return self.seed.org_a.active_kb_namespace

    @property
    def kb_ns_b(self) -> str:
        return self.seed.org_b.active_kb_namespace

    def stored_files(self) -> list[Path]:
        return [p for p in self.root.glob("*") if not p.name.endswith(".tmp")]


def _token_headers(settings: Settings, user: User, role: UserRole) -> dict[str, str]:
    access = create_access_token(
        settings, user_id=user.id, organization_id=user.organization_id, role=role
    )
    admin = create_admin_token(settings, user_id=user.id, organization_id=user.organization_id)
    return {"Authorization": f"Bearer {access}", "X-Admin-Token": admin}


@pytest.fixture
async def schema(db_engine: AsyncEngine) -> AsyncIterator[None]:
    async with db_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield
    finally:
        async with db_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)


@pytest.fixture
def sessions(db_engine: AsyncEngine, schema: None) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db_engine, expire_on_commit=False)


@pytest.fixture
async def seeded(sessions: async_sessionmaker[AsyncSession]) -> _Seed:
    org_a = Organization(id=uuid.uuid4(), name="Org A")
    org_b = Organization(id=uuid.uuid4(), name="Org B")

    def _mk(org: Organization, role: str) -> User:
        return User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash=hash_password(PW),
            role=role,
        )

    admin, user, user_v, admin_b = (
        _mk(org_a, "admin"),
        _mk(org_a, "user"),
        _mk(org_a, "user"),
        _mk(org_b, "admin"),
    )
    async with sessions() as s:
        for obj in (org_a, org_b, admin, user, user_v, admin_b):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, org_b, admin, user, user_v, admin_b)


@pytest.fixture
async def env(
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[_Env]:
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    settings = get_settings()
    app = create_app()
    root = tmp_path / "store"
    storage = DelStorage(root)
    index = HookedIndex.from_settings(settings)
    app.state.vector_index = index
    app.dependency_overrides[get_file_storage_dep] = lambda: storage
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield _Env(
                http=client,
                app=app,
                sessions=sessions,
                seed=seeded,
                settings=settings,
                storage=storage,
                index=index,
                root=root,
                headers_a=_token_headers(settings, seeded.admin, UserRole.ADMIN),
                headers_b=_token_headers(settings, seeded.admin_b, UserRole.ADMIN),
            )
    finally:
        await app.state.db_engine.dispose()


# -- helpers ---------------------------------------------------------------------------------------
async def upload(
    env: _Env,
    name: str,
    data: bytes | None = None,
    *,
    headers: dict[str, str] | None = None,
    expect: int = 202,
    **form: str,
) -> uuid.UUID:
    payload = data if data is not None else (SEED / name).read_bytes()
    r = await env.http.post(
        URL,
        headers=headers or env.headers_a,
        files={"file": (name, payload, "application/octet-stream")},
        data={"category": "HR", **form},
    )
    assert r.status_code == expect, r.text
    return uuid.UUID(r.json()["id"]) if expect == 202 else uuid.UUID(int=0)


async def read_row(env: _Env, doc_id: uuid.UUID) -> Document | None:
    async with env.sessions() as s:
        return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one_or_none()


async def need_row(env: _Env, doc_id: uuid.UUID) -> Document:
    row = await read_row(env, doc_id)
    assert row is not None
    return row


async def set_status(env: _Env, doc_id: uuid.UUID, status: str) -> None:
    async with env.sessions() as s:
        await s.execute(update(Document).where(Document.id == doc_id).values(status=status))
        await s.commit()


async def delete(
    env: _Env, doc_id: uuid.UUID | str, headers: dict[str, str] | None = None
) -> httpx.Response:
    return await env.http.delete(f"{URL}/{doc_id}", headers=headers or env.headers_a)


def records_of(index: InMemoryVectorIndex, namespace: str, doc_id: uuid.UUID) -> dict[str, Any]:
    prefix = f"{doc_id}#"
    return {
        rid: rec
        for rid, rec in index.namespaces.get(namespace, {}).items()
        if rid.startswith(prefix)
    }


Snapshot = dict[str, tuple[list[float], dict[str, Any]]]


def snapshot_of(index: InMemoryVectorIndex, namespace: str, doc_id: uuid.UUID) -> Snapshot:
    return {
        rid: (list(rec.values), dict(rec.metadata))
        for rid, rec in records_of(index, namespace, doc_id).items()
    }


def namespace_snapshot(index: InMemoryVectorIndex, namespace: str) -> Snapshot:
    return {
        rid: (list(rec.values), dict(rec.metadata))
        for rid, rec in index.namespaces.get(namespace, {}).items()
    }


async def query_kb(
    env: _Env, values: Sequence[float], top_k: int | None = None, scope: Scope | None = None
) -> list[VectorMatch]:
    async with env.sessions() as s:
        repo = VectorRepository(s, env.index, dimension=env.settings.embedding_dim)
        return await repo.query(
            scope or env.seed.scope_admin, values, top_k=top_k or env.settings.top_k
        )


async def ready_filtered(env: _Env, matches: list[VectorMatch]) -> list[VectorMatch]:
    """The FS-3.2 guard, emulated: keep only matches whose document is ``ready`` in Postgres."""
    ids = {m.doc_id for m in matches}
    if not ids:
        return []
    async with env.sessions() as s:
        ready = set(
            (
                await s.execute(
                    select(Document.id).where(Document.id.in_(ids), Document.status == "ready")
                )
            ).scalars()
        )
    return [m for m in matches if m.doc_id in ready]


async def assert_gone_from_retrieval(env: _Env, snap: Snapshot, doc_id: uuid.UUID) -> None:
    """Non-vacuous: callers check the precondition (vectors existed) before the delete."""
    for values, _md in snap.values():
        assert all(m.doc_id != doc_id for m in await query_kb(env, values))


async def assert_top1_per_chunk(env: _Env, snap: Snapshot, doc_id: uuid.UUID) -> None:
    assert snap
    for rid, (values, md) in snap.items():
        index = int(rid.removeprefix(f"{doc_id}#"))
        kept = await ready_filtered(env, await query_kb(env, values))
        assert kept and kept[0].doc_id == doc_id
        assert kept[0].chunk_index == index or kept[0].text == md["text"]


def assert_deletes_targeted(index: InMemoryVectorIndex, targets: Sequence[Document]) -> None:
    allowed = {(t.namespace, f"{t.id}#") for t in targets}
    for call in index.calls_of("delete"):
        assert call.prefix and call.prefix.endswith("#")
        assert (call.namespace, call.prefix) in allowed, (call.namespace, call.prefix)


def assert_error(r: httpx.Response, status: int, code: str, message: str) -> None:
    assert r.status_code == status, r.text
    err = r.json()["error"]
    assert err["code"] == code
    assert err["message"] == message
    assert err["request_id"] == r.headers["X-Request-ID"]


def assert_files(env: _Env, row: Document, *, present: bool) -> None:
    keys = [row.raw_path] + ([row.text_path] if row.text_path else [])
    assert len(keys) == 2 or not present
    for key in keys:
        assert (env.root / key).exists() is present, key


def assert_all_gone(env: _Env, row: Document, after_row: Document | None) -> None:
    assert after_row is None
    assert records_of(env.index, row.namespace, row.id) == {}
    assert_files(env, row, present=False)


async def ready_doc(env: _Env, name: str, data: bytes | None = None) -> Document:
    doc_id = await upload(env, name, data)
    row = await need_row(env, doc_id)
    assert row.status == "ready"
    assert row.text_path is not None
    assert len(records_of(env.index, row.namespace, row.id)) == row.chunk_count
    return row


# -- H1 / EV-01 / EV-02 ----------------------------------------------------------------------------
async def test_AC_2_4_06_delete_removes_vectors_files_and_row(env: _Env) -> None:  # EV-01
    a = await ready_doc(env, CODE)
    b = await ready_doc(env, REMOTE)
    snap_a, snap_b = (
        snapshot_of(env.index, env.kb_ns, a.id),
        snapshot_of(env.index, env.kb_ns, b.id),
    )
    assert len(snap_a) == a.chunk_count and len(snap_b) == b.chunk_count
    # prechecks, so the "gone" checks below are not vacuous
    first_a = next(iter(snap_a.values()))[0]
    assert (await query_kb(env, first_a))[0].doc_id == a.id
    await assert_top1_per_chunk(env, snap_b, b.id)
    probe = await FakeEmbeddingProvider.from_settings(env.settings).embed_query(
        "What is the gift limit per gift?", usage=_NoUsage()
    )
    before = await ready_filtered(env, await query_kb(env, probe))
    assert any(m.doc_id == a.id and m.page in (5, 6) for m in before), (
        "precondition: a page 5/6 chunk of the Code of Conduct ranks in the top-k"
    )

    r = await delete(env, a.id)

    assert r.status_code == 204 and r.content == b""
    assert_all_gone(env, a, await read_row(env, a.id))
    await assert_gone_from_retrieval(env, snap_a, a.id)
    assert all(m.doc_id != a.id for m in await query_kb(env, probe))
    assert namespace_snapshot(env.index, env.kb_ns) == snap_b  # B untouched
    row_b = await need_row(env, b.id)
    assert row_b.status == "ready" and row_b.updated_at == b.updated_at
    assert_files(env, b, present=True)
    await assert_top1_per_chunk(env, snap_b, b.id)
    await upload(env, CODE)  # no duplicate left behind: 202
    assert_deletes_targeted(env.index, [a])


async def test_AC_2_4_06_delete_failed_document_leaves_nothing(env: _Env) -> None:  # EV-02
    doc_id = await upload(env, "Scanned_Notice.pdf")
    row = await need_row(env, doc_id)
    assert row.status == "failed"
    assert (env.root / row.raw_path).exists()
    r = await delete(env, doc_id)
    assert r.status_code == 204 and r.content == b""
    assert await read_row(env, doc_id) is None
    assert not (env.root / row.raw_path).exists()
    assert records_of(env.index, row.namespace, row.id) == {}
    assert_deletes_targeted(env.index, [row])


# -- H2 / H3 / H4 / EV-04 --------------------------------------------------------------------------
async def test_AC_2_4_06_storage_error_leaves_deleting_and_second_call_completes(
    env: _Env,
) -> None:  # EV-04 (file step)
    a = await ready_doc(env, REMOTE)
    env.storage.fail_deletes = 1
    r = await delete(env, a.id)
    assert_error(r, 500, "internal_error", INTERNAL_MSG)
    row = await need_row(env, a.id)
    assert row.status == "deleting"
    assert records_of(env.index, a.namespace, a.id) == {}
    assert_files(env, a, present=True)

    r2 = await delete(env, a.id)
    assert r2.status_code == 204 and r2.content == b""
    assert_all_gone(env, a, await read_row(env, a.id))
    assert_deletes_targeted(env.index, [a])


async def test_vector_step_failure_503_leaves_deleting_and_resumes(env: _Env) -> None:  # EV-04
    a = await ready_doc(env, CODE)
    snap = snapshot_of(env.index, env.kb_ns, a.id)
    env.index.fail_with = UpstreamUnavailableError()
    r = await delete(env, a.id)
    assert_error(r, 503, "upstream_unavailable", UPSTREAM_MSG)
    assert (await need_row(env, a.id)).status == "deleting"
    assert snapshot_of(env.index, env.kb_ns, a.id) == snap
    assert_files(env, a, present=True)

    env.index.fail_with = None
    for values, _md in snap.values():  # the guard hides every match of the stuck document
        raw = await query_kb(env, values)
        assert any(m.doc_id == a.id for m in raw)
        assert all(m.doc_id != a.id for m in await ready_filtered(env, raw))

    r2 = await delete(env, a.id)
    assert r2.status_code == 204
    assert_all_gone(env, a, await read_row(env, a.id))
    assert_deletes_targeted(env.index, [a])


async def test_row_step_failure_500_leaves_deleting_and_resumes(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:  # EV-04 (row step)
    a = await ready_doc(env, REMOTE)
    original = DocumentRepository.delete_deleting
    calls = 0

    async def flaky(self: DocumentRepository, *args: Any, **kwargs: Any) -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("db hiccup")
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(DocumentRepository, "delete_deleting", flaky)
    r = await delete(env, a.id)
    assert_error(r, 500, "internal_error", INTERNAL_MSG)
    assert (await need_row(env, a.id)).status == "deleting"
    assert records_of(env.index, a.namespace, a.id) == {}
    assert_files(env, a, present=False)

    r2 = await delete(env, a.id)
    assert r2.status_code == 204
    assert await read_row(env, a.id) is None
    assert_deletes_targeted(env.index, [a])


# -- H5 / EV-03 ------------------------------------------------------------------------------------
async def test_deleting_is_committed_before_external_calls_and_hidden_from_duplicates(
    env: _Env,
) -> None:  # EV-03
    a = await ready_doc(env, CODE)
    snap = snapshot_of(env.index, env.kb_ns, a.id)
    probe = next(iter(snap.values()))[0]
    seen: list[str] = []

    async def before_delete(namespace: str, prefix: str) -> None:
        assert (await need_row(env, a.id)).status == "deleting"
        raw = await query_kb(env, probe)
        assert any(m.doc_id == a.id for m in raw)  # the vectors still exist ...
        assert all(m.doc_id != a.id for m in await ready_filtered(env, raw))  # ... the guard hides
        seen.append("vectors")

    async def on_delete(key: str) -> None:
        assert (await need_row(env, a.id)).status == "deleting"
        seen.append("files")

    env.index.before_delete = before_delete
    env.storage.on_delete = on_delete
    assert (await delete(env, a.id)).status_code == 204
    assert seen == ["vectors", "files", "files"]
    env.index.before_delete = None
    env.storage.on_delete = None

    # the H2 stuck state: the row stays 'deleting', and does not count as a duplicate
    again = await ready_doc(env, CODE)
    env.storage.fail_deletes = 1
    assert (await delete(env, again.id)).status_code == 500
    assert (await need_row(env, again.id)).status == "deleting"
    await upload(env, CODE)  # same bytes, same name: 202, not 409
    assert_deletes_targeted(env.index, [a, again])


# -- H6 / EV-05 ------------------------------------------------------------------------------------
async def test_row_already_deleting_is_resumed(env: _Env) -> None:  # EV-05
    a = await ready_doc(env, CODE)
    await set_status(env, a.id, "deleting")
    r = await delete(env, a.id)
    assert r.status_code == 204 and r.content == b""
    assert_all_gone(env, a, await read_row(env, a.id))
    assert_deletes_targeted(env.index, [a])


# -- H7 --------------------------------------------------------------------------------------------
async def test_unknown_or_already_deleted_id_404(env: _Env) -> None:
    a = await ready_doc(env, REMOTE)
    r = await delete(env, uuid.uuid4())
    assert_error(r, 404, "not_found", NOT_FOUND_MSG)
    assert env.index.calls_of("delete") == []
    assert (await need_row(env, a.id)).status == "ready"
    assert (await delete(env, a.id)).status_code == 204
    assert_error(await delete(env, a.id), 404, "not_found", NOT_FOUND_MSG)
    assert_deletes_targeted(env.index, [a])


# -- H8 / EV-08 ------------------------------------------------------------------------------------
async def test_other_org_admin_cannot_delete_404_and_nothing_changes(env: _Env) -> None:  # EV-08
    a = await ready_doc(env, CODE)
    b_id = await upload(env, REMOTE, headers=env.headers_b)
    b = await need_row(env, b_id)
    snap_a, snap_b = (
        namespace_snapshot(env.index, env.kb_ns),
        namespace_snapshot(env.index, env.kb_ns_b),
    )
    assert snap_a and snap_b and env.kb_ns != env.kb_ns_b
    r = await delete(env, a.id, headers=env.headers_b)
    assert_error(r, 404, "not_found", NOT_FOUND_MSG)
    row = await need_row(env, a.id)
    assert (row.status, row.updated_at) == ("ready", a.updated_at)
    assert namespace_snapshot(env.index, env.kb_ns) == snap_a
    assert namespace_snapshot(env.index, env.kb_ns_b) == snap_b
    assert_files(env, a, present=True)
    assert env.index.calls_of("delete") == []
    assert (await need_row(env, b.id)).status == "ready"
    assert_deletes_targeted(env.index, [])


# -- H9 / EV-08 ------------------------------------------------------------------------------------
def _pipeline(env: _Env) -> IngestionPipeline:
    ctx = JobContext("test-request", env.sessions)

    @asynccontextmanager
    async def units() -> AsyncIterator[JobRepositories]:
        async with ctx.session() as session:
            yield JobRepositories(
                documents=DocumentRepository(session),
                vectors=VectorRepository(session, env.index, dimension=env.settings.embedding_dim),
                usage=UsageLogRepository(session),
            )

    return IngestionPipeline(
        units,
        env.storage,
        FakeEmbeddingProvider.from_settings(env.settings),
        get_chunker(env.settings),
        batch_size=env.settings.embedding_batch_size,
    )


async def personal_ready(env: _Env, scope: Scope, filename: str, data: bytes) -> Document:
    detected = detect_type(data, max_upload_mb=10)
    key = await env.storage.save(data)
    async with env.sessions() as s:
        row = await DocumentRepository(s).create_pending(
            scope,
            doc_scope=DocScope.PERSONAL,
            filename=filename,
            mime_type=detected.mime_type,
            size_bytes=len(data),
            content_hash=hashlib.sha256(data).hexdigest(),
            raw_path=key,
            category=None,
            effective_date=None,
        )
        await s.commit()
    assert await _pipeline(env).run(row.id) is IngestOutcome.READY
    return await need_row(env, row.id)


async def test_admin_route_cannot_delete_personal_document_404(env: _Env) -> None:  # EV-08
    data = (SEED / REMOTE).read_bytes()
    mine = await personal_ready(env, env.seed.scope_user, "Mine.txt", data)
    snap = snapshot_of(env.index, mine.namespace, mine.id)
    assert snap
    r = await delete(env, mine.id)
    assert_error(r, 404, "not_found", NOT_FOUND_MSG)
    row = await need_row(env, mine.id)
    assert (row.status, row.updated_at) == ("ready", mine.updated_at)
    assert snapshot_of(env.index, mine.namespace, mine.id) == snap
    assert_files(env, mine, present=True)
    assert env.index.calls_of("delete") == []
    assert_deletes_targeted(env.index, [])


# -- H10 / EV-08 -----------------------------------------------------------------------------------
@pytest.mark.parametrize("case", ["no_admin_token", "user_token_forged_header"])
async def test_delete_requires_admin_session(env: _Env, case: str) -> None:  # EV-08
    a = await ready_doc(env, REMOTE)
    if case == "no_admin_token":
        headers = {"Authorization": env.headers_a["Authorization"]}
    else:
        user_access = create_access_token(
            env.settings,
            user_id=env.seed.user.id,
            organization_id=env.seed.org_a.id,
            role=UserRole.USER,
        )
        headers = {
            "Authorization": f"Bearer {user_access}",
            "X-Admin-Token": env.headers_a["X-Admin-Token"],
        }
    r = await delete(env, a.id, headers=headers)
    assert_error(r, 403, "admin_session_required", "Unlock Admin Mode to continue.")
    row = await need_row(env, a.id)
    assert (row.status, row.updated_at) == ("ready", a.updated_at)
    assert env.index.calls_of("delete") == []
    assert_deletes_targeted(env.index, [])


async def test_delete_with_malformed_id_is_422(env: _Env) -> None:  # EV-08
    r = await delete(env, "not-a-uuid")
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"
    assert r.json()["error"]["message"] == "Some fields are missing or invalid."
    assert_deletes_targeted(env.index, [])


# -- H11 / H12 / EV-12 -----------------------------------------------------------------------------
async def _replace_pair(env: _Env, *, leftover: bool = False) -> tuple[Document, Document]:
    v1_id = await upload(env, POLICY, V1)
    v1 = await need_row(env, v1_id)
    if leftover:

        async def fail_v1(namespace: str, prefix: str) -> None:
            if prefix == f"{v1.id}#":
                raise UpstreamUnavailableError()

        env.index.before_delete = fail_v1
    v2_id = await upload(env, POLICY, V2, on_conflict="replace")
    env.index.before_delete = None
    v1, v2 = await need_row(env, v1_id), await need_row(env, v2_id)
    assert (v1.status, v2.status) == ("superseded", "ready")
    if leftover:  # precondition: the failed post-swap delete left v1's vectors behind
        assert v1.chunk_count and len(records_of(env.index, v1.namespace, v1.id)) == v1.chunk_count
    else:
        assert records_of(env.index, v1.namespace, v1.id) == {}
    return v1, v2


@pytest.mark.parametrize("leftover", [False, True])
async def test_delete_after_replace_removes_all_versions(env: _Env, leftover: bool) -> None:
    v1, v2 = await _replace_pair(env, leftover=leftover)  # EV-12
    mark = len(env.index.calls)
    r = await delete(env, v2.id)
    assert r.status_code == 204 and r.content == b""
    for row in (v1, v2):
        assert_all_gone(env, row, await read_row(env, row.id))
    assert env.stored_files() == []
    deletes = [(c.namespace, c.prefix) for c in env.index.calls[mark:] if c.op == "delete"]
    assert deletes == [(v1.namespace, f"{v1.id}#"), (v2.namespace, f"{v2.id}#")]
    assert_deletes_targeted(env.index, [v1, v2])


async def test_delete_superseded_version_directly_leaves_current_version(env: _Env) -> None:
    v1, v2 = await _replace_pair(env)  # EV-12
    snap2 = snapshot_of(env.index, v2.namespace, v2.id)
    assert snap2
    r = await delete(env, v1.id)
    assert r.status_code == 204
    assert await read_row(env, v1.id) is None
    assert_files(env, v1, present=False)
    row2 = await need_row(env, v2.id)
    assert row2.status == "ready"
    assert snapshot_of(env.index, v2.namespace, v2.id) == snap2
    assert_files(env, v2, present=True)
    await assert_top1_per_chunk(env, snap2, v2.id)
    assert_deletes_targeted(env.index, [v1])


# -- H13 / EV-05 -----------------------------------------------------------------------------------
async def test_concurrent_deletes_finish_cleanly(env: _Env) -> None:  # EV-05
    a = await ready_doc(env, CODE)
    results = await asyncio.gather(delete(env, a.id), delete(env, a.id))
    codes = sorted(r.status_code for r in results)
    assert set(codes) <= {204, 404}, codes
    assert 204 in codes
    assert_all_gone(env, a, await read_row(env, a.id))
    assert_deletes_targeted(env.index, [a])


# -- H14 / EV-13 -----------------------------------------------------------------------------------
def _haystack(record: logging.LogRecord) -> str:
    return logging.Formatter().format(record) + repr(vars(record))


async def test_delete_logs_ids_only(env: _Env, caplog: pytest.LogCaptureFixture) -> None:  # EV-13
    paragraphs = [
        f"Paragraph {i} describes policy item number {i} with distinct words zeta{i} alpha{i} "
        f"beta{i} gamma{i} delta{i} covering the topic in plain detail for all staff members."
        for i in range(30)
    ]
    first = "\n\n".join([*paragraphs, MARKER]).encode()
    second = "\n\n".join([MARKER, *paragraphs]).encode()
    one = await ready_doc(env, MARKER_NAME, first)
    two = await ready_doc(env, "Second_" + MARKER_NAME, second)
    keys = [one.raw_path, one.text_path, two.raw_path, two.text_path]
    caplog.set_level(logging.INFO)
    caplog.clear()

    assert (await delete(env, one.id)).status_code == 204
    env.storage.fail_deletes = 1
    assert (await delete(env, two.id)).status_code == 500

    def only(message: str, doc: Document) -> logging.LogRecord:
        found = [
            r
            for r in caplog.records
            if r.getMessage() == message and r.__dict__.get("doc_id") == str(doc.id)
        ]
        assert len(found) == 1, message
        return found[0]

    started, deleted = only("document delete started", one), only("document deleted", one)
    for rec, doc in ((started, one), (deleted, one)):
        assert rec.__dict__["doc_id"] == str(doc.id)
        assert rec.__dict__["rows"] == 1
    assert deleted.__dict__["vectors_deleted"] == one.chunk_count
    incomplete = only("document delete incomplete", two)
    assert incomplete.__dict__["step"] == "files"
    assert incomplete.__dict__["error_type"] == "StorageError"
    for r in caplog.records:
        hay = _haystack(r)
        assert MARKER not in hay and "Zebra quartz" not in hay and "Secret_Name_Marker" not in hay
        assert not any(k and k in hay for k in keys)
    assert_deletes_targeted(env.index, [one, two])


# -- H15 / EV-09 -----------------------------------------------------------------------------------
async def test_corrupted_namespace_is_never_followed(env: _Env) -> None:  # EV-09
    a = await ready_doc(env, CODE)
    b_id = await upload(env, REMOTE, headers=env.headers_b)
    assert records_of(env.index, env.kb_ns_b, b_id)
    async with env.sessions() as s:
        await s.execute(update(Document).where(Document.id == a.id).values(namespace=env.kb_ns_b))
        await s.commit()
    snap_b = namespace_snapshot(env.index, env.kb_ns_b)
    mark = len(env.index.calls)
    r = await delete(env, a.id)
    assert_error(r, 500, "internal_error", INTERNAL_MSG)
    assert (await need_row(env, a.id)).status == "deleting"
    assert namespace_snapshot(env.index, env.kb_ns_b) == snap_b
    assert all(c.namespace != env.kb_ns_b for c in env.index.calls[mark:])
    assert_deletes_targeted(env.index, [])


# -- S1 / EV-10 ------------------------------------------------------------------------------------
def _units(env: _Env) -> Callable[[], Any]:
    """Built like ``provide_deletion_units`` in core/deps.py."""

    @asynccontextmanager
    async def units() -> AsyncIterator[DeletionRepositories]:
        async with env.sessions() as session:
            try:
                yield DeletionRepositories(
                    DocumentRepository(session),
                    VectorRepository(session, env.index, dimension=env.settings.embedding_dim),
                    AuditLogRepository(session),
                )
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    return units


async def test_one_pipeline_personal_delete_in_owner_namespace_nulls_chat(env: _Env) -> None:
    seed = env.seed  # EV-10
    remote = (SEED / REMOTE).read_bytes()
    other_bytes = (BACKEND / "eval" / "uploads" / "Project_Brief_Alpha.pdf").read_bytes()
    kb = await ready_doc(env, CODE)
    mine = await personal_ready(env, seed.scope_user, "Mine.txt", remote)
    other = await personal_ready(env, seed.scope_user, "Other.pdf", other_bytes)
    theirs = await personal_ready(env, seed.scope_v, "Mine.txt", remote)
    assert mine.namespace == f"org_{seed.org_a.id}_user_{seed.user.id}"
    async with env.sessions() as s:
        chat = Chat(
            organization_id=seed.org_a.id, user_id=seed.user.id, mode="upload", document_id=mine.id
        )
        s.add(chat)
        await s.commit()
    snap_mine = snapshot_of(env.index, mine.namespace, mine.id)
    snap_v = namespace_snapshot(env.index, theirs.namespace)
    snap_kb = namespace_snapshot(env.index, env.kb_ns)
    snap_other = snapshot_of(env.index, other.namespace, other.id)
    assert snap_mine and snap_v and snap_kb and snap_other

    service = DocumentDeletionService(_units(env), env.storage)
    await service.delete(seed.scope_user, DocScope.PERSONAL, mine.id)

    assert records_of(env.index, mine.namespace, mine.id) == {}
    assert await read_row(env, mine.id) is None
    assert_files(env, mine, present=False)
    async with env.sessions() as s:
        chats = list((await s.execute(select(Chat))).scalars())
    assert [(c.id, c.document_id) for c in chats] == [(chat.id, None)]
    assert namespace_snapshot(env.index, theirs.namespace) == snap_v
    assert namespace_snapshot(env.index, env.kb_ns) == snap_kb
    assert snapshot_of(env.index, other.namespace, other.id) == snap_other
    for row in (theirs, kb, other):
        assert (await need_row(env, row.id)).status == "ready"
        assert_files(env, row, present=True)
    assert_deletes_targeted(env.index, [mine])

    with pytest.raises(NotFoundError):
        await service.delete(seed.scope_v, DocScope.PERSONAL, other.id)
    assert snapshot_of(env.index, other.namespace, other.id) == snap_other
    assert (await need_row(env, other.id)).status == "ready"
    assert_deletes_targeted(env.index, [mine])
