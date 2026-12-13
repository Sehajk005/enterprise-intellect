"""POST /documents/{id}/retry for personal documents over HTTP (spec 4.1.4, H1-H10).

Needs the db container: ``docker compose up -d db``. A failed document is made by breaking the
app's fake embedding provider before the upload; "fixing the fake" sets it back to None.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.deps import get_file_storage_dep, provide_job_runner
from app.core.errors import UpstreamUnavailableError
from app.core.scope import Scope
from app.core.security import create_access_token, create_admin_token, hash_password
from app.main import create_app
from app.models import AuditLog, Base, Chat, Document, Message, Organization, User
from app.models.enums import DocScope, MessageRole, UserRole
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.repositories.documents import DocumentRepository
from app.repositories.messages import MessageRepository
from app.services.startup_recovery import INTERRUPTED_MESSAGE
from tests.fakes import RecordingJobRunner, TempDirFileStorage

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/documents"
SEED = Path(__file__).resolve().parents[2] / "seed_docs"
NOT_FOUND = "This item doesn't exist or you don't have access."
NOT_FAILED = "Only failed documents can be retried."
UPSTREAM_FAILED_MSG = (
    "This document failed to process. The AI service was temporarily unavailable. "
    "Retry to try again."
)
REMOTE = "Remote_Work_Guidelines.txt"
MARKER = "Zebra quartz policy marker 7731."
TEXT_A = b"Remote work is allowed up to three days a week.\nManagers approve the schedule.\n"
TEXT_B = b"Office hours are nine to five.\nBadges are required at the front desk.\n"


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
    recorder: RecordingJobRunner
    sessions: async_sessionmaker[AsyncSession]
    seed: _Seed

    def h(self, user: User, extra: dict[str, str] | None = None) -> dict[str, str]:
        token = create_access_token(
            get_settings(),
            user_id=user.id,
            organization_id=user.organization_id,
            role=UserRole(user.role),
        )
        return {"Authorization": f"Bearer {token}", **(extra or {})}

    def real_runner(self) -> None:
        del self.app.dependency_overrides[provide_job_runner]

    @property
    def embeddings(self) -> FakeEmbeddingProvider:
        return cast(FakeEmbeddingProvider, self.app.state.embedding_provider)

    def break_fake(self) -> None:
        self.embeddings.fail_with = UpstreamUnavailableError()

    def fix_fake(self) -> None:
        self.embeddings.fail_with = None

    def embed_total(self) -> int:
        return sum(c.count for c in self.embeddings.calls)

    async def row(self, doc_id: str | uuid.UUID) -> Document:
        async with self.sessions() as s:
            return (
                await s.execute(select(Document).where(Document.id == uuid.UUID(str(doc_id))))
            ).scalar_one()

    async def chat(self, chat_id: str) -> Chat:
        async with self.sessions() as s:
            return (await s.execute(select(Chat).where(Chat.id == uuid.UUID(chat_id)))).scalar_one()

    async def count(self, model: type) -> int:
        async with self.sessions() as s:
            return int(await s.scalar(select(func.count()).select_from(model)) or 0)

    async def set_status(self, doc_id: str | uuid.UUID, status: str) -> None:
        async with self.sessions() as s:
            await s.execute(
                update(Document).where(Document.id == uuid.UUID(str(doc_id))).values(status=status)
            )
            await s.commit()

    def ns(self, user: User) -> str:
        return f"org_{user.organization_id}_user_{user.id}"

    def kb_ns(self) -> str:
        return f"org_{self.seed.org_a.id}_kb"

    def index_ids(self, namespace: str) -> list[str]:
        return list(self.app.state.vector_index.ids(namespace))

    def records_of(self, namespace: str, doc_id: str | uuid.UUID) -> list[str]:
        prefix = f"{doc_id}#"
        return [i for i in self.index_ids(namespace) if i.startswith(prefix)]

    async def upload(
        self, user: User, data: bytes, filename: str, form: dict[str, str] | None = None
    ) -> httpx.Response:
        return await self.http.post(
            URL,
            headers=self.h(user),
            files={"file": (filename, data, "application/octet-stream")},
            data=form or {},
        )

    async def retry(
        self, user: User, doc_id: str | uuid.UUID, extra: dict[str, str] | None = None
    ) -> httpx.Response:
        return await self.http.post(f"{URL}/{doc_id}/retry", headers=self.h(user, extra))

    async def messages(self, user: User, chat_id: str) -> None:
        scope = Scope(user.organization_id, user.id, UserRole(user.role))
        async with self.sessions() as s:
            repo = MessageRepository(s)
            await repo.insert(scope, uuid.UUID(chat_id), role=MessageRole.USER, content="q1")
            await repo.insert(scope, uuid.UUID(chat_id), role=MessageRole.ASSISTANT, content="a1")
            await s.commit()

    async def chat_messages(self, user: User, chat_id: str) -> list[tuple[str, str, str]]:
        r = await self.http.get(f"/api/v1/chats/{chat_id}", headers=self.h(user))
        assert r.status_code == 200, r.text
        return [(m["id"], m["role"], m["content"]) for m in r.json()["messages"]]

    async def failed_upload(self, user: User, data: bytes | None = None, name: str = REMOTE) -> Any:
        """Upload with the fake broken (real runner); leaves the fake broken. Returns the body."""
        self.break_fake()
        payload = data if data is not None else (SEED / REMOTE).read_bytes()
        r = await self.upload(user, payload, name)
        assert r.status_code == 202, r.text
        body = r.json()
        row = await self.row(body["id"])
        assert row.status == "failed"
        assert row.error_message == UPSTREAM_FAILED_MSG
        assert self.records_of(self.ns(user), row.id) == []
        return body


def assert_error(r: httpx.Response, status: int, code: str, message: str) -> None:
    assert r.status_code == status, r.text
    err = r.json()["error"]
    assert (err["code"], err["message"]) == (code, message)
    assert err["request_id"] == r.headers["X-Request-ID"]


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
            yield _Env(client, app, recorder, sessions, seeded)
    finally:
        await app.state.db_engine.dispose()


async def test_AC_4_1_04_failed_personal_document_retries_to_ready_with_same_chat(
    env: _Env,
) -> None:
    env.real_runner()
    u = env.seed.u
    body = await env.failed_upload(u)
    doc_id, chat_id = body["id"], body["chat_id"]
    assert chat_id
    await env.messages(u, chat_id)
    before_msgs = await env.chat_messages(u, chat_id)
    assert len(before_msgs) == 2
    chats_before = await env.count(Chat)

    env.fix_fake()
    r = await env.retry(u, doc_id)
    assert r.status_code == 202, r.text
    out = r.json()
    assert out["id"] == doc_id
    assert out["status"] == "pending"
    assert out["error_message"] is None
    assert out["scope"] == "personal"
    assert out["chat_id"] == chat_id

    row = await env.row(doc_id)
    assert row.status == "ready"
    mine = env.records_of(env.ns(u), doc_id)
    assert row.chunk_count == len(mine) and mine
    assert env.records_of(env.kb_ns(), doc_id) == []
    assert env.records_of(env.ns(env.seed.v), doc_id) == []

    lst = (await env.http.get("/api/v1/chats?mode=upload", headers=env.h(u))).json()
    assert [(c["id"], c["document_id"]) for c in lst] == [(chat_id, doc_id)]
    detail = (await env.http.get(f"/api/v1/chats/{chat_id}", headers=env.h(u))).json()
    assert detail["document_status"] == "ready"
    assert await env.chat_messages(u, chat_id) == before_msgs
    assert await env.count(Chat) == chats_before


async def test_AC_4_1_04_retry_on_ready_personal_document_is_409(env: _Env) -> None:
    env.real_runner()
    u = env.seed.u
    r = await env.upload(u, TEXT_A, "Notes.txt")
    assert r.status_code == 202, r.text
    doc_id = r.json()["id"]
    before = await env.row(doc_id)
    assert before.status == "ready"
    ids, total = env.index_ids(env.ns(u)), env.embed_total()

    resp = await env.retry(u, doc_id)
    assert_error(resp, 409, "conflict", NOT_FAILED)
    after = await env.row(doc_id)
    assert after.status == "ready" and after.updated_at == before.updated_at
    assert env.index_ids(env.ns(u)) == ids
    assert env.embed_total() == total


@pytest.mark.parametrize("status", ["pending", "processing", "superseded", "deleting"])
async def test_retry_on_non_failed_personal_statuses_is_409(env: _Env, status: str) -> None:
    env.real_runner()
    u = env.seed.u
    r = await env.upload(u, TEXT_A, "Notes.txt")
    doc_id = r.json()["id"]
    await env.set_status(doc_id, status)
    total = env.embed_total()
    resp = await env.retry(u, doc_id)
    assert_error(resp, 409, "conflict", NOT_FAILED)
    assert (await env.row(doc_id)).status == status
    assert env.embed_total() == total


async def test_AC_4_1_04_other_users_retry_is_404(env: _Env) -> None:
    env.real_runner()
    u = env.seed.u
    body = await env.failed_upload(u)
    doc_id = body["id"]
    failed = await env.row(doc_id)
    env.fix_fake()
    total = env.embed_total()
    admin_token = create_admin_token(
        get_settings(), user_id=env.seed.ad.id, organization_id=env.seed.ad.organization_id
    )
    for user, extra in (
        (env.seed.v, None),
        (env.seed.w, None),
        (env.seed.ad, None),
        (env.seed.ad, {"X-Admin-Token": admin_token}),
    ):
        resp = await env.retry(user, doc_id, extra)
        assert_error(resp, 404, "not_found", NOT_FOUND)
    after = await env.row(doc_id)
    assert after.status == "failed" and after.error_message == failed.error_message
    assert env.embed_total() == total
    assert await env.count(AuditLog) == 0

    own = await env.retry(u, doc_id)
    assert own.status_code == 202, own.text
    assert (await env.row(doc_id)).status == "ready"


async def test_personal_retry_route_rejects_kb_unknown_and_malformed_ids(env: _Env) -> None:
    ad = env.seed.ad
    async with env.sessions() as s:
        kb = await DocumentRepository(s).create_pending(
            Scope(ad.organization_id, ad.id, UserRole.ADMIN),
            doc_scope=DocScope.KB,
            filename="Kb.txt",
            mime_type="text/plain",
            size_bytes=5,
            content_hash="b" * 64,
            raw_path="kb-raw",
            category="HR",
            effective_date=None,
            version_group_id=None,
            version=1,
        )
        await s.commit()
    await env.set_status(kb.id, "failed")
    assert_error(await env.retry(ad, kb.id), 404, "not_found", NOT_FOUND)
    assert (await env.row(kb.id)).status == "failed"
    assert_error(await env.retry(env.seed.u, uuid.uuid4()), 404, "not_found", NOT_FOUND)

    bad = await env.retry(env.seed.u, "not-a-uuid")
    assert bad.status_code == 422, bad.text
    err = bad.json()["error"]
    assert err["code"] == "validation_error"
    assert "path.doc_id" in str(bad.json())

    anon = await env.http.post(f"{URL}/{uuid.uuid4()}/retry")
    assert anon.status_code == 401
    assert anon.json()["error"]["code"] == "unauthorized"


async def test_NFR_4_1_03_personal_retry_not_audited_logged_with_request_id(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    env.real_runner()
    u = env.seed.u
    text = f"{MARKER}\nAnother line of text for the file.\n".encode()
    body = await env.failed_upload(u, text, "Secret_Name_Marker.txt")
    env.fix_fake()
    caplog.clear()
    caplog.set_level(logging.INFO)
    rid = str(uuid.uuid4())
    resp = await env.retry(u, body["id"], {"X-Request-ID": rid})
    assert resp.status_code == 202, resp.text
    assert await env.count(AuditLog) == 0
    done = [x for x in caplog.records if x.getMessage() == "retry accepted"]
    assert len(done) == 1
    assert done[0].doc_id == body["id"]  # type: ignore[attr-defined]
    assert getattr(done[0], "_ei_request_id") == resp.headers["X-Request-ID"]  # noqa: B009
    for x in caplog.records:
        assert "Secret_Name_Marker" not in str(x.__dict__) + x.getMessage()
        assert MARKER not in str(x.__dict__) + x.getMessage()


async def test_FR_4_1_04_retried_failed_replace_moves_chat_and_clears_cache(env: _Env) -> None:
    env.real_runner()
    u = env.seed.u
    env.fix_fake()
    r1 = await env.upload(u, TEXT_A, "Notes.txt")
    assert r1.status_code == 202, r1.text
    v1, chat_id = r1.json()["id"], r1.json()["chat_id"]
    assert (await env.row(v1)).status == "ready"
    async with env.sessions() as s:
        await s.execute(
            update(Document)
            .where(Document.id == uuid.UUID(v1))
            .values(
                summary="old summary",
                key_points={"points": ["a"]},
                summary_prompt_version="v1",
                key_points_prompt_version="v1",
            )
        )
        await s.commit()
    await env.messages(u, chat_id)
    msgs = await env.chat_messages(u, chat_id)
    title = (await env.chat(chat_id)).title

    env.break_fake()
    r2 = await env.upload(u, TEXT_B, "Notes.txt", {"on_conflict": "replace"})
    assert r2.status_code == 202, r2.text
    v2 = r2.json()["id"]
    assert r2.json()["chat_id"] == chat_id
    assert (await env.row(v2)).status == "failed"
    assert (await env.row(v1)).status == "ready"
    assert str((await env.chat(chat_id)).document_id) == v1

    env.fix_fake()
    resp = await env.retry(u, v2)
    assert resp.status_code == 202, resp.text
    assert resp.json()["chat_id"] == chat_id
    new, old = await env.row(v2), await env.row(v1)
    assert new.status == "ready"
    assert old.status == "superseded" and str(old.superseded_by) == v2
    assert env.records_of(env.ns(u), v1) == []
    assert env.records_of(env.ns(u), v2)
    chat = await env.chat(chat_id)
    assert str(chat.document_id) == v2 and chat.title == title
    assert await env.chat_messages(u, chat_id) == msgs
    assert new.summary is None and new.key_points is None
    assert new.summary_prompt_version is None and new.key_points_prompt_version is None
    lst = (await env.http.get("/api/v1/chats?mode=upload", headers=env.h(u))).json()
    assert [c["id"] for c in lst] == [chat_id]


async def test_interrupted_personal_document_is_retried_by_owner(env: _Env) -> None:
    u = env.seed.u
    r = await env.upload(u, TEXT_A, "Notes.txt")
    assert r.status_code == 202, r.text
    doc_id, chat_id = r.json()["id"], r.json()["chat_id"]
    assert (await env.row(doc_id)).status == "pending"
    async with env.sessions() as s:
        await s.execute(
            update(Document)
            .where(Document.id == uuid.UUID(doc_id))
            .values(status="failed", error_message=INTERRUPTED_MESSAGE)
        )
        await s.commit()
    env.real_runner()
    env.fix_fake()
    resp = await env.retry(u, doc_id)
    assert resp.status_code == 202, resp.text
    assert resp.json()["chat_id"] == chat_id
    row = await env.row(doc_id)
    assert row.status == "ready"
    assert env.records_of(env.ns(u), doc_id)
    assert env.records_of(env.kb_ns(), doc_id) == []


async def test_concurrent_personal_retries_one_wins(env: _Env) -> None:
    env.real_runner()
    u = env.seed.u
    body = await env.failed_upload(u)
    env.fix_fake()
    total = env.embed_total()
    a, b = await asyncio.gather(env.retry(u, body["id"]), env.retry(u, body["id"]))
    assert sorted([a.status_code, b.status_code]) == [202, 409]
    loser = a if a.status_code == 409 else b
    assert_error(loser, 409, "conflict", NOT_FAILED)
    row = await env.row(body["id"])
    assert row.status == "ready"
    assert env.embed_total() - total == row.chunk_count


async def test_personal_retry_that_fails_again_stays_failed_and_can_retry(env: _Env) -> None:
    env.real_runner()
    u = env.seed.u
    body = await env.failed_upload(u)
    doc_id, chat_id = body["id"], body["chat_id"]
    r = await env.retry(u, doc_id)
    assert r.status_code == 202, r.text
    row = await env.row(doc_id)
    assert row.status == "failed" and row.error_message == UPSTREAM_FAILED_MSG
    assert env.records_of(env.ns(u), doc_id) == []
    got = (await env.http.get(f"{URL}/{doc_id}", headers=env.h(u))).json()
    assert got["status"] == "failed"
    assert got["error_message"] == UPSTREAM_FAILED_MSG
    assert got["chat_id"] == chat_id

    env.fix_fake()
    again = await env.retry(u, doc_id)
    assert again.status_code == 202, again.text
    assert (await env.row(doc_id)).status == "ready"


_ = Message  # imported for model registration parity with the other suites
