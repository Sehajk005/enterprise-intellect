"""Audit log writes of the KB document admin actions against a real database (spec 2.4.8, I1-I11).

Fixtures and helpers follow test_admin_delete_db.py / test_admin_retry_db.py (copied, not imported).
The BackgroundTasks job runs inside the HTTP call, so a response already sees the finished job.
"""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.deps import get_file_storage_dep
from app.core.errors import UpstreamUnavailableError
from app.core.scope import Scope
from app.core.security import create_access_token, create_admin_token, hash_password
from app.main import create_app
from app.models import AuditLog, Base, Document, Organization, User
from app.models.enums import AuditAction, DocScope, UserRole
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.storage import StorageError
from app.repositories.audit_log import AuditLogRepository
from app.repositories.documents import DocumentRepository
from app.repositories.vectors import VectorRepository
from app.services.document_delete import DeletionRepositories, DocumentDeletionService
from app.services.ingestion import IngestionService, UploadRequest
from tests.fakes import RecordingJobRunner, TempDirFileStorage

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[2]
SEED = BACKEND / "seed_docs"
PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/admin/documents"
NOT_FAILED_MSG = "Only failed documents can be retried."
INTERNAL_MSG = "Something went wrong on our side. Please try again."
REMOTE = "Remote_Work_Guidelines.txt"
CODE = "Code_of_Conduct.pdf"
POLICY = "Policy.pdf"
V1 = (SEED / "HR_Leave_Policy_v1.pdf").read_bytes()
V2 = (SEED / "HR_Leave_Policy_v2.pdf").read_bytes()
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class DelStorage(TempDirFileStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.fail_deletes = 0

    async def delete(self, key: str) -> None:
        if self.fail_deletes > 0:
            self.fail_deletes -= 1
            raise StorageError("simulated storage failure")
        await super().delete(key)


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    admin: User
    user: User
    admin_b: User

    @property
    def scope_admin(self) -> Scope:
        return Scope(self.org_a.id, self.admin.id, UserRole.ADMIN)

    @property
    def scope_user(self) -> Scope:
        return Scope(self.org_a.id, self.user.id, UserRole.USER)


@dataclass
class _Env:
    http: httpx.AsyncClient
    app: FastAPI
    sessions: async_sessionmaker[AsyncSession]
    seed: _Seed
    settings: Settings
    storage: DelStorage
    index: InMemoryVectorIndex
    root: Path
    headers_a: dict[str, str]
    headers_b: dict[str, str]

    @property
    def embeddings(self) -> FakeEmbeddingProvider:
        return cast(FakeEmbeddingProvider, self.app.state.embedding_provider)

    def break_fake(self) -> None:
        self.embeddings.fail_with = UpstreamUnavailableError()

    def fix_fake(self) -> None:
        self.embeddings.fail_with = None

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

    admin, user, admin_b = _mk(org_a, "admin"), _mk(org_a, "user"), _mk(org_b, "admin")
    async with sessions() as s:
        for obj in (org_a, org_b, admin, user, admin_b):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, org_b, admin, user, admin_b)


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
    index = InMemoryVectorIndex.from_settings(settings)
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
async def post_upload(
    env: _Env,
    name: str,
    data: bytes | None = None,
    *,
    headers: dict[str, str] | None = None,
    **form: str,
) -> httpx.Response:
    payload = data if data is not None else (SEED / name).read_bytes()
    return await env.http.post(
        URL,
        headers=headers or env.headers_a,
        files={"file": (name, payload, "application/octet-stream")},
        data={"category": "HR", **form},
    )


async def upload(
    env: _Env, name: str, data: bytes | None = None, *, expect: int = 202, **form: str
) -> uuid.UUID:
    r = await post_upload(env, name, data, **cast(Any, form))
    assert r.status_code == expect, r.text
    return uuid.UUID(r.json()["id"]) if expect == 202 else uuid.UUID(int=0)


async def need_row(env: _Env, doc_id: uuid.UUID) -> Document:
    async with env.sessions() as s:
        row = (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one_or_none()
    assert row is not None
    return row


async def doc_count(env: _Env) -> int:
    async with env.sessions() as s:
        return int((await s.execute(select(func.count()).select_from(Document))).scalar_one())


async def set_status(env: _Env, doc_id: uuid.UUID, status: str) -> None:
    async with env.sessions() as s:
        await s.execute(update(Document).where(Document.id == doc_id).values(status=status))
        await s.commit()


async def audit_rows(env: _Env, action: str | None = None) -> list[AuditLog]:
    async with env.sessions() as s:
        stmt = select(AuditLog).order_by(AuditLog.created_at)
        if action is not None:
            stmt = stmt.where(AuditLog.action == action)
        return list((await s.execute(stmt)).scalars())


async def audit_count(env: _Env) -> int:
    return len(await audit_rows(env))


def delete(env: _Env, doc_id: uuid.UUID | str) -> Any:
    return env.http.delete(f"{URL}/{doc_id}", headers=env.headers_a)


def retry(env: _Env, doc_id: uuid.UUID | str) -> Any:
    return env.http.post(f"{URL}/{doc_id}/retry", headers=env.headers_a)


def assert_error(r: httpx.Response, status: int, code: str, message: str | None = None) -> None:
    assert r.status_code == status, r.text
    err = r.json()["error"]
    assert err["code"] == code
    if message is not None:
        assert err["message"] == message


# -- I1 ---------------------------------------------------------------------------------------------
async def test_AC_2_4_08_upload_writes_exactly_one_doc_upload_row(env: _Env) -> None:
    r = await post_upload(env, REMOTE)
    assert r.status_code == 202, r.text
    body = r.json()
    rows = await audit_rows(env)
    assert len(rows) == 1
    row = rows[0]
    assert row.action == "doc.upload"
    assert row.actor_user_id == env.seed.admin.id
    assert row.organization_id == env.seed.org_a.id
    assert row.target_document_id == uuid.UUID(body["id"])
    assert row.detail == {"filename": REMOTE}
    assert row.request_id == r.headers["X-Request-ID"]
    assert (await need_row(env, uuid.UUID(body["id"]))).status == "ready"
    assert len(await audit_rows(env)) == 1  # the job wrote none


# -- I2 ---------------------------------------------------------------------------------------------
async def test_AC_2_4_08_name_conflict_then_keep_both(env: _Env) -> None:
    await upload(env, POLICY, V1)
    assert await audit_count(env) == 1
    r = await post_upload(env, POLICY, V2)
    assert_error(r, 409, "duplicate_name")
    assert await audit_count(env) == 1
    r = await post_upload(env, POLICY, V2, on_conflict="keep_both", new_filename=POLICY)
    assert_error(r, 409, "duplicate_name")
    assert await audit_count(env) == 1
    new_id = await upload(env, POLICY, V2, on_conflict="keep_both", new_filename="Policy (2).pdf")
    rows = await audit_rows(env, "doc.upload")
    assert len(rows) == 2
    assert rows[1].target_document_id == new_id
    assert rows[1].detail == {"filename": "Policy (2).pdf"}
    assert await audit_rows(env, "doc.replace") == []


# -- I3 ---------------------------------------------------------------------------------------------
async def test_AC_2_4_08_replace_writes_one_doc_replace_row_and_swap_writes_none(
    env: _Env,
) -> None:
    v1_id = await upload(env, POLICY, V1)
    v2_id = await upload(env, POLICY, V2, on_conflict="replace")
    assert (await need_row(env, v2_id)).status == "ready"  # the swap ran
    assert (await need_row(env, v1_id)).status == "superseded"
    replaces = await audit_rows(env, "doc.replace")
    assert len(replaces) == 1
    row = replaces[0]
    assert row.target_document_id == v2_id
    assert row.actor_user_id == env.seed.admin.id
    assert row.detail == {
        "filename": POLICY,
        "old_version": 1,
        "new_version": 2,
        "old_document_id": str(v1_id),
    }
    uploads = await audit_rows(env, "doc.upload")
    assert [u.target_document_id for u in uploads] == [v1_id]


# -- I4 ---------------------------------------------------------------------------------------------
async def test_AC_2_4_08_retry_writes_one_doc_retry_row(env: _Env) -> None:
    env.break_fake()
    doc_id = await upload(env, REMOTE)
    assert (await need_row(env, doc_id)).status == "failed"
    assert [r.action for r in await audit_rows(env)] == ["doc.upload"]
    env.fix_fake()
    r = await retry(env, doc_id)
    assert r.status_code == 202, r.text
    rows = await audit_rows(env, "doc.retry")
    assert len(rows) == 1
    assert rows[0].target_document_id == doc_id
    assert rows[0].actor_user_id == env.seed.admin.id
    assert rows[0].detail == {"filename": REMOTE, "version": 1}
    assert rows[0].request_id == r.headers["X-Request-ID"]
    assert (await need_row(env, doc_id)).status == "ready"
    r = await retry(env, doc_id)
    assert_error(r, 409, "conflict", NOT_FAILED_MSG)
    assert len(await audit_rows(env, "doc.retry")) == 1


# -- I5 ---------------------------------------------------------------------------------------------
async def test_AC_2_4_08_delete_writes_one_doc_delete_row_that_survives(env: _Env) -> None:
    doc_id = await upload(env, REMOTE)
    version = (await need_row(env, doc_id)).version
    r = await delete(env, doc_id)
    assert r.status_code == 204
    async with env.sessions() as s:
        gone = (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one_or_none()
    assert gone is None
    rows = await audit_rows(env, "doc.delete")
    assert len(rows) == 1
    assert rows[0].target_document_id == doc_id
    assert rows[0].detail == {"filename": REMOTE, "version": version}
    assert rows[0].actor_user_id == env.seed.admin.id
    assert rows[0].request_id == r.headers["X-Request-ID"]


# -- I6 ---------------------------------------------------------------------------------------------
async def test_failed_delete_writes_no_row_resume_writes_one(env: _Env) -> None:
    doc_id = await upload(env, REMOTE)
    env.storage.fail_deletes = 1
    r = await delete(env, doc_id)
    assert_error(r, 500, "internal_error", INTERNAL_MSG)
    assert (await need_row(env, doc_id)).status == "deleting"
    assert await audit_rows(env, "doc.delete") == []
    assert (await delete(env, doc_id)).status_code == 204
    assert len(await audit_rows(env, "doc.delete")) == 1
    assert_error(await delete(env, doc_id), 404, "not_found")
    assert len(await audit_rows(env, "doc.delete")) == 1


# -- I7 ---------------------------------------------------------------------------------------------
async def test_refused_actions_write_no_audit_rows(env: _Env) -> None:
    await upload(env, POLICY, V1)
    env.break_fake()
    failed_id = await upload(env, REMOTE)
    env.fix_fake()
    assert (await need_row(env, failed_id)).status == "failed"
    before = await audit_count(env)
    assert before == 2

    assert_error(await post_upload(env, POLICY, V1), 409, "duplicate_identical")
    assert await audit_count(env) == before
    r = await post_upload(env, POLICY, V1, on_conflict="replace")
    assert_error(r, 409, "duplicate_identical")
    assert await audit_count(env) == before
    assert_error(await post_upload(env, REMOTE), 409, "duplicate_identical")
    assert await audit_count(env) == before

    v2_id = await upload(env, POLICY, V2, on_conflict="replace")
    after_replace = await audit_count(env)
    assert after_replace == before + 1
    await set_status(env, v2_id, "pending")
    other = (SEED / CODE).read_bytes()
    r = await post_upload(env, POLICY, other, on_conflict="replace")
    assert r.status_code == 409, r.text
    assert await audit_count(env) == after_replace

    assert_error(await post_upload(env, "Image.png", PNG), 415, "unsupported_file")
    assert_error(await delete(env, uuid.uuid4()), 404, "not_found")
    assert_error(await retry(env, uuid.uuid4()), 404, "not_found")
    assert await audit_count(env) == after_replace


# -- I8 ---------------------------------------------------------------------------------------------
async def test_personal_scope_service_calls_write_no_audit(env: _Env) -> None:
    scope = env.seed.scope_user
    jobs = RecordingJobRunner()

    async def _job(ctx: Any, doc_id: uuid.UUID) -> None:
        return None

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

    async def run_upload(data: bytes, **kw: Any) -> uuid.UUID:
        async with env.sessions() as s:
            service = IngestionService(
                DocumentRepository(s),
                env.storage,
                jobs,
                env.settings,
                ingest_job=_job,
                audit=AuditLogRepository(s),
            )
            out = await service.start_upload(
                scope, DocScope.PERSONAL, UploadRequest(data=data, filename="Mine.pdf", **kw)
            )
            await s.commit()
            return out.id

    first = await run_upload(V1)
    await set_status(env, first, "ready")
    second = await run_upload(V2, on_conflict="replace")
    await set_status(env, second, "failed")
    async with env.sessions() as s:
        service = IngestionService(
            DocumentRepository(s),
            env.storage,
            jobs,
            env.settings,
            ingest_job=_job,
            audit=AuditLogRepository(s),
        )
        await service.retry(scope, DocScope.PERSONAL, second)
        await s.commit()
    await DocumentDeletionService(units, env.storage).delete(scope, DocScope.PERSONAL, second)
    assert await audit_count(env) == 0
    assert len(jobs.calls) == 3


# -- I9 ---------------------------------------------------------------------------------------------
async def test_audit_rows_are_scoped_to_actor_org(env: _Env) -> None:
    other_actor, other_org = uuid.uuid4(), uuid.uuid4()
    a_id = await upload(
        env,
        REMOTE,
        actor_user_id=str(other_actor),
        organization_id=str(other_org),
        target_document_id=str(uuid.uuid4()),
    )
    r = await post_upload(env, CODE, headers=env.headers_b)
    assert r.status_code == 202, r.text
    b_id = uuid.UUID(r.json()["id"])
    rows = await audit_rows(env)
    by_org = {row.organization_id: row for row in rows}
    assert len(rows) == 2
    assert by_org[env.seed.org_a.id].actor_user_id == env.seed.admin.id
    assert by_org[env.seed.org_a.id].target_document_id == a_id
    assert by_org[env.seed.org_b.id].actor_user_id == env.seed.admin_b.id
    assert by_org[env.seed.org_b.id].target_document_id == b_id


# -- I10 --------------------------------------------------------------------------------------------
async def test_record_stores_target_document_id_and_defaults_null(env: _Env) -> None:
    target = uuid.uuid4()
    async with env.sessions() as s:
        repo = AuditLogRepository(s)
        await repo.record(env.seed.scope_admin, AuditAction.DOC_DELETE, target_document_id=target)
        await repo.record(env.seed.scope_admin, AuditAction.ADMIN_UNLOCK)
        await s.commit()
    rows = await audit_rows(env)
    assert {r.action: r.target_document_id for r in rows} == {
        "doc.delete": target,
        "admin.unlock": None,
    }
    async with env.sessions() as s:
        with pytest.raises(TypeError):
            await AuditLogRepository(s).record(
                cast(Any, object()), AuditAction.DOC_DELETE, target_document_id=target
            )


# -- I11 --------------------------------------------------------------------------------------------
async def test_upload_rolls_back_when_audit_insert_fails(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(self: AuditLogRepository, *a: Any, **k: Any) -> None:
        raise RuntimeError("audit down")

    monkeypatch.setattr(AuditLogRepository, "record", boom)
    r = await post_upload(env, REMOTE)
    assert_error(r, 500, "internal_error", INTERNAL_MSG)
    assert await doc_count(env) == 0
    assert env.stored_files() == []
    assert env.index.namespaces.get(env.seed.org_a.active_kb_namespace, {}) == {}
