"""POST /documents against a real database (spec 4.1.1, docker compose up -d db)."""

import hashlib
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.db import DbSession
from app.core.deps import get_chat_repository, get_file_storage_dep, provide_job_runner
from app.core.errors import NO_TEXT_LAYER_MESSAGE
from app.core.jobs import ingest_document
from app.core.scope import Scope
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models import AuditLog, Base, Chat, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository
from tests.fakes import RecordingJobRunner, TempDirFileStorage

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/documents"
SEED = Path(__file__).resolve().parents[2] / "seed_docs"
UNSUPPORTED = "Only PDF, DOCX and TXT files up to 10 MB are supported."
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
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
    recorder: RecordingJobRunner
    root: Path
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

    async def rows(self) -> list[Document]:
        async with self.sessions() as s:
            return list((await s.execute(select(Document).order_by(Document.created_at))).scalars())

    async def chats(self) -> list[Chat]:
        async with self.sessions() as s:
            return list((await s.execute(select(Chat).order_by(Chat.created_at))).scalars())

    def stored(self) -> list[Path]:
        return list(self.root.glob("*")) if self.root.exists() else []

    def real_runner(self) -> None:
        del self.app.dependency_overrides[provide_job_runner]

    async def post(
        self,
        user: User,
        data: bytes,
        filename: str,
        form: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        return await self.http.post(
            URL,
            headers={**self.h(user), **(headers or {})},
            files={"file": (filename, data, "application/octet-stream")},
            data=form or {},
        )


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
    root = tmp_path / "store"
    storage = TempDirFileStorage(root)
    app.dependency_overrides[provide_job_runner] = lambda: recorder
    app.dependency_overrides[get_file_storage_dep] = lambda: storage
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield _Env(client, app, recorder, root, sessions, seeded)
    finally:
        await app.state.db_engine.dispose()


@pytest.mark.parametrize(
    "name",
    ["Remote_Work_Guidelines.txt", "IT_Acceptable_Use.docx", "Code_of_Conduct.pdf"],
)
async def test_ac_4_1_01_upload_202_under_1s_with_chat_id(env: _Env, name: str) -> None:
    u = env.seed.u
    started = time.perf_counter()
    r = await env.post(u, (SEED / name).read_bytes(), name)
    assert time.perf_counter() - started < 1.0
    assert r.status_code == 202, r.text
    body = r.json()
    assert set(body) == DOC_KEYS
    assert (body["scope"], body["status"], body["version"]) == ("personal", "pending", 1)
    for key in ("category", "effective_date", "uploaded_by_email", "error_message"):
        assert body[key] is None
    chat_id = uuid.UUID(body["chat_id"])
    rows = await env.rows()
    assert len(rows) == 1
    doc = rows[0]
    assert doc.owner_user_id == u.id and doc.uploaded_by == u.id
    assert doc.namespace == f"org_{env.seed.org_a.id}_user_{u.id}"
    chats = await env.chats()
    assert len(chats) == 1
    assert chats[0].id == chat_id
    assert (chats[0].mode, chats[0].user_id, str(chats[0].document_id)) == (
        "upload",
        u.id,
        body["id"],
    )
    assert env.recorder.calls == [(ingest_document, (doc.id,))]


async def test_ac_4_1_01_vectors_only_in_callers_namespace(env: _Env) -> None:
    env.real_runner()
    u = env.seed.u
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    r = await env.post(u, data, "Remote_Work_Guidelines.txt")
    assert r.status_code == 202, r.text
    doc = (await env.rows())[0]
    assert doc.status == "ready"
    index = env.app.state.vector_index
    ns = f"org_{env.seed.org_a.id}_user_{u.id}"
    ids = index.ids(ns)
    assert ids and len(ids) == doc.chunk_count
    assert all(i.startswith(f"{doc.id}#") for i in ids)
    non_empty = {k for k, v in index.snapshot().items() if v}
    assert non_empty == {ns}


async def test_ac_4_1_01_chat_listed_in_get_chats_mode_upload(env: _Env) -> None:
    u = env.seed.u
    body = (await env.post(u, b"Hello there.\n", "A.txt")).json()
    up = (await env.http.get("/api/v1/chats?mode=upload", headers=env.h(u))).json()
    assert len(up) == 1
    item = up[0]
    assert item["id"] == body["chat_id"]
    assert (item["mode"], item["document_id"]) == ("upload", body["id"])
    assert (item["document_status"], item["title"]) == ("pending", "New chat")
    kb = (await env.http.get("/api/v1/chats?mode=kb", headers=env.h(u))).json()
    assert kb == []
    detail = await env.http.get(f"/api/v1/chats/{body['chat_id']}", headers=env.h(u))
    assert detail.status_code == 200


async def test_other_users_cannot_see_upload_chat_404(env: _Env) -> None:
    body = (await env.post(env.seed.u, b"Hello there.\n", "A.txt")).json()
    for other in (env.seed.v, env.seed.w):
        lst = await env.http.get("/api/v1/chats?mode=upload", headers=env.h(other))
        assert lst.json() == []
        r = await env.http.get(f"/api/v1/chats/{body['chat_id']}", headers=env.h(other))
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "not_found"
        assert r.json()["error"]["message"] == "This chat doesn't exist or you don't have access."


class _FailingChats(ChatRepository):
    async def create_upload(self, scope: Scope, **kw: Any) -> Chat:
        raise RuntimeError("boom")


async def test_fr_4_1_02_same_transaction_chat_failure_rolls_back_document(env: _Env) -> None:
    def factory(session: DbSession) -> ChatRepository:
        return _FailingChats(session)

    env.app.dependency_overrides[get_chat_repository] = factory
    r = await env.post(env.seed.u, b"Hello there.\n", "A.txt")
    assert r.status_code == 500
    err = r.json()["error"]
    assert err["code"] == "internal_error"
    assert "request_id" in err
    assert await env.rows() == []
    assert await env.chats() == []
    assert env.stored() == []
    assert env.recorder.calls == []


async def test_upload_requires_login_401(env: _Env) -> None:
    r = await env.http.post(URL, files={"file": ("A.txt", b"Hello.\n", "text/plain")})
    assert r.status_code == 401
    assert await env.rows() == [] and await env.chats() == []
    assert env.stored() == [] and env.recorder.calls == []


async def test_unsupported_type_415_and_oversize_413_store_nothing(env: _Env) -> None:
    r = await env.post(env.seed.u, PNG, "x.png")
    assert r.status_code == 415
    assert r.json()["error"]["code"] == "unsupported_file"
    assert r.json()["error"]["message"] == UNSUPPORTED
    big = b"a" * (get_settings().max_upload_bytes + 1)
    r = await env.post(env.seed.u, big, "big.txt")
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "unsupported_file"
    assert r.json()["error"]["message"] == UNSUPPORTED
    assert await env.rows() == [] and await env.chats() == []
    assert env.stored() == [] and env.recorder.calls == []


async def test_duplicate_identical_409_dialog_payload_no_second_chat(env: _Env) -> None:
    u = env.seed.u
    first = (await env.post(u, b"Same.\n", "Same.txt")).json()
    r = await env.post(u, b"Same.\n", "Other.txt")
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "duplicate_identical"
    assert err["details"]["kind"] == "duplicate_identical"
    assert err["details"]["existing"]["id"] == first["id"]
    assert err["details"]["allowed_actions"] == ["cancel"]
    assert len(await env.rows()) == 1 and len(await env.chats()) == 1


async def test_duplicate_name_409_then_keep_both_gets_its_own_chat(env: _Env) -> None:
    u = env.seed.u
    first = (await env.post(u, b"Content A.\n", "Notes.txt")).json()
    async with env.sessions() as s:  # a pending version is in flight: Replace needs it settled
        doc = (await s.execute(select(Document))).scalar_one()
        doc.status = "ready"
        await s.commit()
    r = await env.post(u, b"Content B.\n", "Notes.txt")
    assert r.status_code == 409
    details = r.json()["error"]["details"]
    assert r.json()["error"]["code"] == "duplicate_name"
    assert details["allowed_actions"] == ["replace", "keep_both", "cancel"]
    assert details["suggested_filename"] == "Notes (2).txt"
    r2 = await env.post(
        u,
        b"Content B.\n",
        "Notes.txt",
        form={"on_conflict": "keep_both", "new_filename": details["suggested_filename"]},
    )
    assert r2.status_code == 202, r2.text
    assert r2.json()["chat_id"] not in (None, first["chat_id"])
    chats = await env.chats()
    assert len(chats) == 2
    assert len({c.document_id for c in chats}) == 2


async def test_personal_upload_ignores_category_and_effective_date_fields(env: _Env) -> None:
    r = await env.post(
        env.seed.u,
        b"Hello there.\n",
        "A.txt",
        form={"category": "HR", "effective_date": "2026-01-15"},
    )
    assert r.status_code == 202, r.text
    assert r.json()["category"] is None and r.json()["effective_date"] is None
    doc = (await env.rows())[0]
    assert doc.category is None and doc.effective_date is None


async def test_admin_personal_upload_uses_own_namespace_and_is_not_audited(env: _Env) -> None:
    ad, u = env.seed.ad, env.seed.u
    r1 = await env.post(ad, b"Admin note.\n", "Admin.txt")
    r2 = await env.post(u, b"User note.\n", "User.txt")
    assert r1.status_code == 202 and r2.status_code == 202
    assert r1.json()["scope"] == r2.json()["scope"] == "personal"
    admin_doc = next(d for d in await env.rows() if str(d.id) == r1.json()["id"])
    assert admin_doc.namespace == f"org_{env.seed.org_a.id}_user_{ad.id}"
    assert admin_doc.owner_user_id == ad.id
    async with env.sessions() as s:
        assert await s.scalar(select(func.count()).select_from(AuditLog)) == 0


async def test_nfr_4_1_03_upload_logged_with_request_id_no_filename(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    rid = str(uuid.uuid4())
    r = await env.post(
        env.seed.u, b"Hello there.\n", "Secret_Name.txt", headers={"X-Request-ID": rid}
    )
    assert r.status_code == 202, r.text
    accepted = [x for x in caplog.records if x.getMessage() == "upload accepted"]
    assert len(accepted) == 1
    rec = accepted[0]
    assert rec.doc_scope == "personal"  # type: ignore[attr-defined]
    assert rec.chat_id == r.json()["chat_id"]  # type: ignore[attr-defined]
    assert getattr(rec, "_ei_request_id") == r.headers["X-Request-ID"]  # noqa: B009
    for x in caplog.records:
        assert "Secret_Name" not in x.getMessage()
        assert "Secret_Name" not in str(x.__dict__)


async def test_edge_users_a_and_b_upload_same_file_no_conflict(env: _Env) -> None:
    env.real_runner()
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    ru = await env.post(env.seed.u, data, "Remote_Work_Guidelines.txt")
    rv = await env.post(env.seed.v, data, "Remote_Work_Guidelines.txt")
    assert ru.status_code == rv.status_code == 202
    assert len(await env.rows()) == 2 and len(await env.chats()) == 2
    index = env.app.state.vector_index
    org = env.seed.org_a.id
    for user, resp in ((env.seed.u, ru), (env.seed.v, rv)):
        ids = index.ids(f"org_{org}_user_{user.id}")
        assert ids and all(i.startswith(f"{resp.json()['id']}#") for i in ids)


async def test_edge_file_identical_to_kb_document_allowed(env: _Env) -> None:
    data = b"Shared policy text.\n"
    admin_scope = Scope(env.seed.org_a.id, env.seed.ad.id, UserRole.ADMIN)
    async with env.sessions() as s:
        await DocumentRepository(s).create_pending(
            admin_scope,
            doc_scope=DocScope.KB,
            filename="Policy.txt",
            mime_type="text/plain",
            size_bytes=len(data),
            content_hash=hashlib.sha256(data).hexdigest(),
            raw_path="raw",
            category="HR",
            effective_date=None,
        )
        await s.commit()
    r = await env.post(env.seed.u, data, "Policy.txt")
    assert r.status_code == 202, r.text
    assert r.json()["chat_id"] is not None


async def test_processing_failure_keeps_chat_with_failed_status(env: _Env) -> None:
    env.real_runner()
    u = env.seed.u
    r = await env.post(u, (SEED / "Scanned_Notice.pdf").read_bytes(), "Scanned_Notice.pdf")
    assert r.status_code == 202, r.text
    doc = (await env.rows())[0]
    assert doc.status == "failed"
    assert doc.error_message == NO_TEXT_LAYER_MESSAGE
    assert env.app.state.vector_index.ids(f"org_{env.seed.org_a.id}_user_{u.id}") == set()
    lst = (await env.http.get("/api/v1/chats?mode=upload", headers=env.h(u))).json()
    assert len(lst) == 1
    assert lst[0]["id"] == r.json()["chat_id"]
    assert lst[0]["document_status"] == "failed"
