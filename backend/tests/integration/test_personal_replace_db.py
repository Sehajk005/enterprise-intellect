"""Personal duplicates and Replace over HTTP (spec 4.1.2, docker compose up -d db)."""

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
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.deps import get_file_storage_dep, provide_job_runner
from app.core.errors import NO_TEXT_LAYER_MESSAGE
from app.core.jobs import ingest_document
from app.core.scope import Scope
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models import AuditLog, Base, Chat, Document, Organization, User
from app.models.enums import DocScope, MessageRole, UserRole
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository
from app.repositories.messages import MessageRepository
from app.services.ingestion_job import JOB_FAILED_MESSAGE
from tests.fakes import RecordingJobRunner, TempDirFileStorage

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/documents"
SEED = Path(__file__).resolve().parents[2] / "seed_docs"
TEXT_A = b"Remote work is allowed up to three days a week.\nManagers approve the schedule.\n"
TEXT_B = b"Office days are now Tuesday and Thursday only.\nHybrid staff book a desk first.\n"
TEXT_C = b"Parental leave is sixteen weeks for every employee.\nApply through the HR portal.\n"
CONFLICT_MESSAGE = "No file with this name exists any more. Upload it again."
IN_FLIGHT = "A new version of this file is still processing."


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

    async def row(self, doc_id: str | uuid.UUID) -> Document:
        async with self.sessions() as s:
            return (
                await s.execute(select(Document).where(Document.id == uuid.UUID(str(doc_id))))
            ).scalar_one()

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

    async def replace(self, user: User, data: bytes, filename: str) -> httpx.Response:
        return await self.post(user, data, filename, form={"on_conflict": "replace"})

    async def set_status(self, doc_id: str | uuid.UUID, status: str) -> None:
        async with self.sessions() as s:
            await s.execute(
                update(Document).where(Document.id == uuid.UUID(str(doc_id))).values(status=status)
            )
            await s.commit()

    async def set_cache(self, doc_id: str | uuid.UUID) -> None:
        async with self.sessions() as s:
            await s.execute(
                update(Document)
                .where(Document.id == uuid.UUID(str(doc_id)))
                .values(
                    summary="old",
                    key_points={"points": []},
                    summary_prompt_version="summary-v1",
                    key_points_prompt_version="keypoints-v1",
                )
            )
            await s.commit()

    async def add_messages(self, user: User, chat_id: str) -> None:
        scope = Scope(user.organization_id, user.id, UserRole(user.role))
        async with self.sessions() as s:
            repo = MessageRepository(s)
            await repo.insert(scope, uuid.UUID(chat_id), role=MessageRole.USER, content="q1")
            await repo.insert(scope, uuid.UUID(chat_id), role=MessageRole.ASSISTANT, content="a1")
            await s.commit()

    def ns(self, user: User) -> str:
        return f"org_{user.organization_id}_user_{user.id}"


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


async def test_ac_4_1_02_users_a_and_b_upload_same_file_no_conflict(env: _Env) -> None:
    ru = await env.post(env.seed.u, TEXT_A, "Same.txt")
    rv = await env.post(env.seed.v, TEXT_A, "Same.txt")
    assert ru.status_code == rv.status_code == 202
    assert ru.json()["version"] == rv.json()["version"] == 1
    rows = await env.rows()
    assert len(rows) == 2
    assert len({d.owner_user_id for d in rows}) == 2
    assert len({d.version_group_id for d in rows}) == 2
    assert {d.namespace for d in rows} == {env.ns(env.seed.u), env.ns(env.seed.v)}
    chats = await env.chats()
    assert {c.user_id for c in chats} == {env.seed.u.id, env.seed.v.id}
    assert len(chats) == 2


async def test_ac_4_1_02_same_name_different_content_across_users_no_conflict(env: _Env) -> None:
    first = (await env.post(env.seed.u, TEXT_A, "Notes.txt")).json()
    r = await env.post(env.seed.v, TEXT_B, "Notes.txt")
    assert r.status_code == 202, r.text
    assert r.json()["version"] == 1
    assert r.json()["chat_id"] != first["chat_id"]
    chats = {str(c.id): c for c in await env.chats()}
    assert chats[r.json()["chat_id"]].user_id == env.seed.v.id
    assert chats[first["chat_id"]].user_id == env.seed.u.id
    assert str(chats[first["chat_id"]].document_id) == first["id"]
    assert (await env.row(first["id"])).version == 1


async def test_fr_4_1_03_own_duplicates_payload_names_only_own_rows(env: _Env) -> None:
    await env.post(env.seed.v, TEXT_A, "Notes.txt")
    await env.post(env.seed.v, TEXT_C, "Notes (2).txt")
    mine = (await env.post(env.seed.u, TEXT_A, "Notes.txt")).json()
    await env.set_status(mine["id"], "ready")
    rows_before, chats_before = len(await env.rows()), len(await env.chats())
    r1 = await env.post(env.seed.u, TEXT_A, "Notes.txt")
    assert r1.status_code == 409
    e1 = r1.json()["error"]
    assert e1["code"] == "duplicate_identical"
    assert e1["details"]["existing"]["id"] == mine["id"]
    assert e1["details"]["allowed_actions"] == ["cancel"]
    r2 = await env.post(env.seed.u, TEXT_B, "Notes.txt")
    assert r2.status_code == 409
    e2 = r2.json()["error"]
    assert e2["code"] == "duplicate_name"
    assert e2["details"]["existing"]["id"] == mine["id"]
    assert e2["details"]["suggested_filename"] == "Notes (2).txt"
    assert e2["details"]["allowed_actions"] == ["replace", "keep_both", "cancel"]
    assert (len(await env.rows()), len(await env.chats())) == (rows_before, chats_before)


async def test_edge_kb_document_with_same_name_and_content_does_not_conflict(env: _Env) -> None:
    admin_scope = Scope(env.seed.org_a.id, env.seed.ad.id, UserRole.ADMIN)
    async with env.sessions() as s:
        await DocumentRepository(s).create_pending(
            admin_scope,
            doc_scope=DocScope.KB,
            filename="Policy.txt",
            mime_type="text/plain",
            size_bytes=len(TEXT_A),
            content_hash=hashlib.sha256(TEXT_A).hexdigest(),
            raw_path="raw",
            category="HR",
            effective_date=None,
        )
        await s.commit()
    r = await env.post(env.seed.u, TEXT_A, "Policy.txt")
    assert r.status_code == 202, r.text
    assert r.json()["version"] == 1
    assert r.json()["chat_id"] is not None


async def test_ac_4_1_02_replace_keeps_chat_and_messages_cache_null_when_ready(env: _Env) -> None:
    env.real_runner()
    u = env.seed.u
    first = await env.post(u, TEXT_A, "Notes.txt")
    assert first.status_code == 202, first.text
    chat_id = first.json()["chat_id"]
    v1_id = first.json()["id"]
    assert (await env.row(v1_id)).status == "ready"
    await env.add_messages(u, chat_id)
    await env.set_cache(v1_id)
    before = (await env.http.get(f"/api/v1/chats/{chat_id}", headers=env.h(u))).json()
    assert len(before["messages"]) == 2
    conflict = await env.post(u, TEXT_B, "Notes.txt")
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "duplicate_name"
    r = await env.replace(u, TEXT_B, "Notes.txt")
    assert r.status_code == 202, r.text
    assert r.json()["version"] == 2
    assert r.json()["chat_id"] == chat_id
    v2_id = r.json()["id"]
    v2, v1 = await env.row(v2_id), await env.row(v1_id)
    assert v2.status == "ready"
    assert (v1.status, v1.superseded_by) == ("superseded", v2.id)
    chats = await env.chats()
    assert len(chats) == 1
    assert (str(chats[0].id), chats[0].document_id, chats[0].title) == (
        chat_id,
        v2.id,
        before["title"],
    )
    after = (await env.http.get(f"/api/v1/chats/{chat_id}", headers=env.h(u))).json()
    assert after["document_id"] == v2_id and after["document_status"] == "ready"
    assert [(m["id"], m["role"], m["content"]) for m in after["messages"]] == [
        (m["id"], m["role"], m["content"]) for m in before["messages"]
    ]
    assert (v2.summary, v2.key_points) == (None, None)
    assert (v2.summary_prompt_version, v2.key_points_prompt_version) == (None, None)
    lst = (await env.http.get("/api/v1/chats?mode=upload", headers=env.h(u))).json()
    assert len(lst) == 1
    ids = env.app.state.vector_index.ids(env.ns(u))
    assert ids and all(i.startswith(f"{v2_id}#") for i in ids)


async def test_fr_4_1_04_chat_stays_on_old_version_until_ready_202_under_1s(env: _Env) -> None:
    u = env.seed.u
    first = (await env.post(u, TEXT_A, "Notes.txt")).json()
    await env.set_status(first["id"], "ready")
    started = time.perf_counter()
    r = await env.replace(u, TEXT_B, "Notes.txt")
    assert time.perf_counter() - started < 1.0
    assert r.status_code == 202, r.text
    assert r.json()["chat_id"] == first["chat_id"]
    chats = await env.chats()
    assert len(chats) == 1
    assert str(chats[0].document_id) == first["id"]
    lst = (await env.http.get("/api/v1/chats?mode=upload", headers=env.h(u))).json()
    assert [(c["document_id"], c["document_status"]) for c in lst] == [(first["id"], "ready")]
    assert env.recorder.calls[-1] == (ingest_document, (uuid.UUID(r.json()["id"]),))


async def test_edge_replace_while_processing_refused_no_new_chat(env: _Env) -> None:
    u = env.seed.u
    first = (await env.post(u, TEXT_A, "Notes.txt")).json()
    r1 = await env.replace(u, TEXT_B, "Notes.txt")
    assert r1.status_code == 409
    assert r1.json()["error"]["message"] == IN_FLIGHT
    assert r1.json()["error"]["details"]["allowed_actions"] == ["keep_both", "cancel"]
    await env.set_status(first["id"], "ready")
    r2 = await env.replace(u, TEXT_B, "Notes.txt")
    assert r2.status_code == 202, r2.text
    assert r2.json()["chat_id"] == first["chat_id"]
    r3 = await env.replace(u, TEXT_C, "Notes.txt")
    assert r3.status_code == 409
    assert r3.json()["error"]["message"] == IN_FLIGHT
    assert r3.json()["error"]["details"]["allowed_actions"] == ["keep_both", "cancel"]
    chats = await env.chats()
    assert len(chats) == 1 and str(chats[0].document_id) == first["id"]
    assert len(await env.rows()) == 2
    assert len(env.stored()) == 2


async def test_error_failed_replace_keeps_old_version_and_chat_then_next_replace_reuses_it(
    env: _Env,
) -> None:
    env.real_runner()
    u = env.seed.u
    v1_bytes = (SEED / "HR_Leave_Policy_v1.pdf").read_bytes()
    first = await env.post(u, v1_bytes, "Leave.pdf")
    assert first.status_code == 202, first.text
    chat_id, v1_id = first.json()["chat_id"], first.json()["id"]
    assert (await env.row(v1_id)).status == "ready"
    await env.set_cache(v1_id)
    r2 = await env.replace(u, (SEED / "Scanned_Notice.pdf").read_bytes(), "Leave.pdf")
    assert r2.status_code == 202, r2.text
    assert r2.json()["chat_id"] == chat_id
    v2 = await env.row(r2.json()["id"])
    assert (v2.status, v2.error_message) == ("failed", NO_TEXT_LAYER_MESSAGE)
    v1 = await env.row(v1_id)
    assert (v1.status, v1.superseded_by, v1.summary) == ("ready", None, "old")
    chats = await env.chats()
    assert len(chats) == 1 and str(chats[0].document_id) == v1_id
    r3 = await env.replace(u, (SEED / "HR_Leave_Policy_v2.pdf").read_bytes(), "Leave.pdf")
    assert r3.status_code == 202, r3.text
    assert r3.json()["chat_id"] == chat_id
    v3 = await env.row(r3.json()["id"])
    assert v3.status == "ready"
    assert (v3.summary, v3.key_points) == (None, None)
    assert (v3.summary_prompt_version, v3.key_points_prompt_version) == (None, None)
    assert (await env.row(v1_id)).superseded_by == v3.id
    assert (await env.row(v2.id)).superseded_by == v3.id
    chats = await env.chats()
    assert len(chats) == 1 and chats[0].document_id == v3.id


async def test_fr_4_1_04_repoint_is_in_the_ready_transaction(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.real_runner()
    u = env.seed.u
    first = await env.post(u, TEXT_A, "Notes.txt")
    assert first.status_code == 202, first.text

    async def boom(self: ChatRepository, *args: Any, **kw: Any) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(ChatRepository, "repoint_upload_chats", boom)
    r = await env.replace(u, TEXT_B, "Notes.txt")
    assert r.status_code == 202, r.text
    v2, v1 = await env.row(r.json()["id"]), await env.row(first.json()["id"])
    assert (v2.status, v2.error_message) == ("failed", JOB_FAILED_MESSAGE)
    assert (v1.status, v1.superseded_by) == ("ready", None)
    chats = await env.chats()
    assert len(chats) == 1 and chats[0].document_id == v1.id
    ids = env.app.state.vector_index.ids(env.ns(u))
    assert ids and all(i.startswith(f"{v1.id}#") for i in ids)


async def test_nfr_4_1_03_replace_not_audited_logged_with_reused_chat_id(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    u = env.seed.u
    first = (await env.post(u, TEXT_A, "Secret_Name.txt")).json()
    await env.set_status(first["id"], "ready")
    caplog.clear()
    caplog.set_level(logging.INFO)
    rid = str(uuid.uuid4())
    r = await env.post(
        u,
        TEXT_B,
        "Secret_Name.txt",
        form={"on_conflict": "replace"},
        headers={"X-Request-ID": rid},
    )
    assert r.status_code == 202, r.text
    async with env.sessions() as s:
        assert await s.scalar(select(func.count()).select_from(AuditLog)) == 0
    accepted = [x for x in caplog.records if x.getMessage() == "upload accepted"]
    assert len(accepted) == 1
    rec = accepted[0]
    assert rec.doc_scope == "personal"  # type: ignore[attr-defined]
    assert rec.chat_id == first["chat_id"]  # type: ignore[attr-defined]
    assert getattr(rec, "_ei_request_id") == r.headers["X-Request-ID"]  # noqa: B009
    for x in caplog.records:
        assert "Secret_Name" not in x.getMessage()
        assert "Secret_Name" not in str(x.__dict__)


async def test_crafted_replace_of_another_users_file_never_touches_it(env: _Env) -> None:
    first = (await env.post(env.seed.u, TEXT_A, "Notes.txt")).json()
    rows_before, chats_before = len(await env.rows()), len(await env.chats())
    for other in (env.seed.v, env.seed.w):
        r = await env.replace(other, TEXT_B, "Notes.txt")
        assert r.status_code == 409
        assert r.json()["error"]["code"] == "conflict"
        assert r.json()["error"]["message"] == CONFLICT_MESSAGE
    row = await env.row(first["id"])
    assert (row.version, row.status) == (1, "pending")
    assert (len(await env.rows()), len(await env.chats())) == (rows_before, chats_before)
    chats = await env.chats()
    assert str(chats[0].id) == first["chat_id"] and str(chats[0].document_id) == first["id"]
    got = await env.http.get(f"/api/v1/chats/{first['chat_id']}", headers=env.h(env.seed.v))
    assert got.status_code == 404
    assert got.json()["error"]["message"] == "This chat doesn't exist or you don't have access."
