"""GET /documents/{id} against a real database (spec 4.4.2, docker compose up -d db)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.deps import get_file_storage_dep, provide_job_runner
from app.core.errors import UNREADABLE_DOCUMENT_MESSAGE
from app.core.scope import Scope
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models import Base, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.repositories.documents import DocumentRepository
from tests.fakes import RecordingJobRunner, TempDirFileStorage

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/documents"
NOT_FOUND = "This item doesn't exist or you don't have access."
DOC_KEYS = {
    "id",
    "filename",
    "scope",
    "status",
    "error_message",
    "category",
    "effective_date",
    "version",
    "page_count",
    "uploaded_by_email",
    "chat_id",
    "created_at",
}


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    u: User
    v: User
    ad: User
    w: User


@dataclass
class _Env:
    http: httpx.AsyncClient
    app: FastAPI
    sessions: async_sessionmaker[AsyncSession]
    seed: _Seed

    def h(self, user: User) -> dict[str, str]:
        token = create_access_token(
            get_settings(),
            user_id=user.id,
            organization_id=user.organization_id,
            role=UserRole(user.role),
        )
        return {"Authorization": f"Bearer {token}"}

    async def upload(self, user: User, name: str = "A.txt") -> dict[str, object]:
        r = await self.http.post(
            URL,
            headers=self.h(user),
            files={"file": (name, b"Hello there.\n", "application/octet-stream")},
        )
        assert r.status_code == 202, r.text
        body: dict[str, object] = r.json()
        return body

    async def set_status(self, doc_id: str, status: str, error: str | None = None) -> None:
        async with self.sessions() as s:
            await s.execute(
                update(Document)
                .where(Document.id == uuid.UUID(doc_id))
                .values(status=status, error_message=error)
            )
            await s.commit()

    async def get(self, user: User | None, doc_id: str) -> httpx.Response:
        return await self.http.get(f"{URL}/{doc_id}", headers={} if user is None else self.h(user))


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

    def mk(org: Organization, role: str) -> User:
        return User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash=hash_password(PW),
            role=role,
        )

    u, v, ad, w = mk(org_a, "user"), mk(org_a, "user"), mk(org_a, "admin"), mk(org_b, "user")
    async with sessions() as s:
        for obj in (org_a, org_b, u, v, ad, w):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, org_b, u, v, ad, w)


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
    app = create_app()
    recorder = RecordingJobRunner()
    storage = TempDirFileStorage(tmp_path / "store")
    app.dependency_overrides[provide_job_runner] = lambda: recorder
    app.dependency_overrides[get_file_storage_dep] = lambda: storage
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield _Env(client, app, sessions, seeded)
    finally:
        await app.state.db_engine.dispose()


async def test_fr_4_4_02_get_own_document_after_upload(env: _Env) -> None:
    up = await env.upload(env.seed.u)
    r = await env.get(env.seed.u, str(up["id"]))
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == DOC_KEYS | {"summary", "key_points"}
    assert body["summary"] is None and body["key_points"] is None
    assert body["filename"] == "A.txt"
    assert body["status"] == "pending"
    assert body["scope"] == "personal"
    assert body["chat_id"] == up["chat_id"]


async def test_get_failed_document_shows_reason(env: _Env) -> None:
    up = await env.upload(env.seed.u)
    await env.set_status(str(up["id"]), "failed", UNREADABLE_DOCUMENT_MESSAGE)
    r = await env.get(env.seed.u, str(up["id"]))
    assert r.status_code == 200
    assert r.json()["status"] == "failed"
    assert r.json()["error_message"] == UNREADABLE_DOCUMENT_MESSAGE


async def test_scope_isolation_other_users_document_404(env: _Env) -> None:
    up = await env.upload(env.seed.u)
    for other in (env.seed.v, env.seed.w):
        r = await env.get(other, str(up["id"]))
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "not_found"
        assert r.json()["error"]["message"] == NOT_FOUND
        assert "A.txt" not in r.text


async def test_kb_document_is_404_on_personal_route(env: _Env) -> None:
    admin_scope = Scope(env.seed.org_a.id, env.seed.ad.id, UserRole.ADMIN)
    async with env.sessions() as s:
        doc = await DocumentRepository(s).create_pending(
            admin_scope,
            doc_scope=DocScope.KB,
            filename="Handbook.txt",
            mime_type="text/plain",
            size_bytes=5,
            content_hash="kbhash",
            raw_path="kb/raw",
            category="HR",
            effective_date=None,
        )
        await s.commit()
        doc_id = str(doc.id)
    for user in (env.seed.ad, env.seed.u):
        r = await env.get(user, doc_id)
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "not_found"


async def test_unknown_invalid_and_unauthenticated(env: _Env) -> None:
    r = await env.get(env.seed.u, str(uuid.uuid4()))
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"
    bad = await env.get(env.seed.u, "not-a-uuid")
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "validation_error"
    anon = await env.get(None, str(uuid.uuid4()))
    assert anon.status_code == 401


async def test_deleting_document_is_404(env: _Env) -> None:
    up = await env.upload(env.seed.u)
    await env.set_status(str(up["id"]), "deleting")
    r = await env.get(env.seed.u, str(up["id"]))
    assert r.status_code == 404
    async with env.sessions() as s:
        rows = list((await s.execute(select(Document))).scalars())
    assert len(rows) == 1
