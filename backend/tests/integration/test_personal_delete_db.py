"""DELETE /documents/{id} for personal documents over HTTP (spec 4.1.3, H1-H12).

Needs the db container: ``docker compose up -d db``.
"""

import hashlib
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.deps import get_file_storage_dep, provide_job_runner
from app.core.errors import DOCUMENT_DELETED_MESSAGE, NO_TEXT_LAYER_MESSAGE
from app.core.scope import Scope
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models import AuditLog, Base, Chat, Document, Message, Organization, UsageLog, User
from app.models.enums import DocScope, MessageRole, UserRole
from app.providers.storage import StorageError
from app.repositories.documents import DocumentRepository
from app.repositories.messages import MessageRepository
from tests.fakes import RecordingJobRunner, TempDirFileStorage

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/documents"
SEED = Path(__file__).resolve().parents[2] / "seed_docs"
NOT_FOUND = "This item doesn't exist or you don't have access."
CHAT_NOT_FOUND = "This chat doesn't exist or you don't have access."
INTERNAL = "Something went wrong on our side. Please try again."
TEXT_A = b"Remote work is allowed up to three days a week.\nManagers approve the schedule.\n"
MARKER = "Zebra quartz policy marker 7731."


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
    u: User
    v: User
    ad: User
    w: User


@dataclass
class _Env:
    http: httpx.AsyncClient
    app: FastAPI
    recorder: RecordingJobRunner
    storage: DelStorage
    root: Path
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

    async def row(self, doc_id: str | uuid.UUID) -> Document | None:
        async with self.sessions() as s:
            return (
                await s.execute(select(Document).where(Document.id == uuid.UUID(str(doc_id))))
            ).scalar_one_or_none()

    async def chat(self, chat_id: str) -> Chat:
        async with self.sessions() as s:
            return (await s.execute(select(Chat).where(Chat.id == uuid.UUID(chat_id)))).scalar_one()

    async def count(self, model: type) -> int:
        async with self.sessions() as s:
            return int(await s.scalar(select(func.count()).select_from(model)) or 0)

    def stored(self) -> list[Path]:
        return list(self.root.glob("*")) if self.root.exists() else []

    def ns(self, user: User) -> str:
        return f"org_{user.organization_id}_user_{user.id}"

    def index_ids(self, user: User) -> list[str]:
        return list(self.app.state.vector_index.ids(self.ns(user)))

    async def upload(
        self, user: User, data: bytes, filename: str, form: dict[str, str] | None = None
    ) -> httpx.Response:
        return await self.http.post(
            URL,
            headers=self.h(user),
            files={"file": (filename, data, "application/octet-stream")},
            data=form or {},
        )

    async def delete(
        self, user: User, doc_id: str, extra: dict[str, str] | None = None
    ) -> httpx.Response:
        return await self.http.delete(f"{URL}/{doc_id}", headers=self.h(user, extra))

    async def messages(self, user: User, chat_id: str) -> None:
        scope = Scope(user.organization_id, user.id, UserRole(user.role))
        async with self.sessions() as s:
            repo = MessageRepository(s)
            await repo.insert(scope, uuid.UUID(chat_id), role=MessageRole.USER, content="q1")
            await repo.insert(scope, uuid.UUID(chat_id), role=MessageRole.ASSISTANT, content="a1")
            await s.commit()

    async def post_message(self, user: User, chat_id: str) -> httpx.Response:
        return await self.http.post(
            f"/api/v1/chats/{chat_id}/messages",
            headers=self.h(user),
            json={"content": "What is the policy?"},
        )

    def delete_calls(self) -> list[tuple[str, str]]:
        return [(c.namespace, c.prefix) for c in self.app.state.vector_index.calls_of("delete")]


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
    root = tmp_path / "store"
    storage = DelStorage(root)
    app.dependency_overrides[provide_job_runner] = lambda: recorder
    app.dependency_overrides[get_file_storage_dep] = lambda: storage
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield _Env(client, app, recorder, storage, root, sessions, seeded)
    finally:
        await app.state.db_engine.dispose()


async def _ready_upload(env: _Env, user: User, name: str = "Notes.txt") -> dict[str, str]:
    r = await env.upload(user, TEXT_A, name)
    assert r.status_code == 202, r.text
    body: dict[str, str] = r.json()
    row = await env.row(body["id"])
    assert row is not None and row.status == "ready"
    return body


async def test_ac_4_1_03_owner_delete_removes_vectors_files_row_history_loads(env: _Env) -> None:
    env.real_runner()
    name = "Remote_Work_Guidelines.txt"
    data = (SEED / name).read_bytes()
    ru = await env.upload(env.seed.u, data, name)
    rv = await env.upload(env.seed.v, data, name)
    assert ru.status_code == rv.status_code == 202
    u_doc, u_chat = ru.json()["id"], ru.json()["chat_id"]
    v_doc, v_chat = rv.json()["id"], rv.json()["chat_id"]
    await env.messages(env.seed.u, u_chat)
    before = (await env.http.get(f"/api/v1/chats/{u_chat}", headers=env.h(env.seed.u))).json()
    assert len(before["messages"]) == 2
    v_ids = env.index_ids(env.seed.v)
    v_files = len(env.stored())

    r = await env.delete(env.seed.u, u_doc)
    assert r.status_code == 204 and r.content == b""
    assert await env.row(u_doc) is None
    assert env.index_ids(env.seed.u) == []
    assert env.delete_calls() == [(env.ns(env.seed.u), f"{u_doc}#")]
    assert len(env.stored()) == v_files // 2
    after = (await env.http.get(f"/api/v1/chats/{u_chat}", headers=env.h(env.seed.u))).json()
    assert (after["document_id"], after["document_status"]) == (None, None)
    assert [(m["id"], m["role"], m["content"]) for m in after["messages"]] == [
        (m["id"], m["role"], m["content"]) for m in before["messages"]
    ]
    lst = (await env.http.get("/api/v1/chats?mode=upload", headers=env.h(env.seed.u))).json()
    assert [(c["id"], c["document_id"]) for c in lst] == [(u_chat, None)]
    vrow = await env.row(v_doc)
    assert vrow is not None and vrow.status == "ready"
    assert env.index_ids(env.seed.v) == v_ids and v_ids
    assert str((await env.chat(v_chat)).document_id) == v_doc


async def test_ac_4_1_03_message_to_deleted_document_chat_409_document_deleted(env: _Env) -> None:
    env.real_runner()
    body = await _ready_upload(env, env.seed.u)
    await env.messages(env.seed.u, body["chat_id"])
    assert (await env.delete(env.seed.u, body["id"])).status_code == 204
    usage_before = await env.count(UsageLog)
    r = await env.post_message(env.seed.u, body["chat_id"])
    assert r.headers["content-type"].startswith("application/json")
    assert_error(r, 409, "document_deleted", DOCUMENT_DELETED_MESSAGE)
    assert await env.count(Message) == 2
    assert await env.count(UsageLog) == usage_before


async def test_ac_4_1_03_other_users_delete_404_nothing_changes(env: _Env) -> None:
    env.real_runner()
    body = await _ready_upload(env, env.seed.u)
    ids, files = env.index_ids(env.seed.u), len(env.stored())
    for other in (env.seed.v, env.seed.w, env.seed.ad):
        assert_error(await env.delete(other, body["id"]), 404, "not_found", NOT_FOUND)
    row = await env.row(body["id"])
    assert row is not None and row.status == "ready"
    assert env.index_ids(env.seed.u) == ids and len(env.stored()) == files
    assert str((await env.chat(body["chat_id"])).document_id) == body["id"]
    assert env.delete_calls() == []


async def test_message_to_another_users_deleted_chat_404(env: _Env) -> None:
    env.real_runner()
    body = await _ready_upload(env, env.seed.u)
    assert (await env.delete(env.seed.u, body["id"])).status_code == 204
    for other in (env.seed.v, env.seed.w):
        assert_error(
            await env.post_message(other, body["chat_id"]), 404, "not_found", CHAT_NOT_FOUND
        )


async def test_personal_route_cannot_delete_kb_document_but_admin_deletes_own_personal(
    env: _Env,
) -> None:
    env.real_runner()
    admin_scope = Scope(env.seed.org_a.id, env.seed.ad.id, UserRole.ADMIN)
    async with env.sessions() as s:
        kb = await DocumentRepository(s).create_pending(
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
    for user in (env.seed.u, env.seed.ad):
        assert_error(await env.delete(user, str(kb.id)), 404, "not_found", NOT_FOUND)
    kb_row = await env.row(kb.id)
    assert kb_row is not None and kb_row.status == "pending"
    mine = await _ready_upload(env, env.seed.ad, "Mine.txt")
    assert (await env.delete(env.seed.ad, mine["id"])).status_code == 204
    assert await env.row(mine["id"]) is None
    assert (await env.chat(mine["chat_id"])).document_id is None


async def test_unknown_or_already_deleted_404_malformed_422_no_token_401(env: _Env) -> None:
    env.real_runner()
    body = await _ready_upload(env, env.seed.u)
    assert (await env.delete(env.seed.u, body["id"])).status_code == 204
    assert_error(await env.delete(env.seed.u, str(uuid.uuid4())), 404, "not_found", NOT_FOUND)
    assert_error(await env.delete(env.seed.u, body["id"]), 404, "not_found", NOT_FOUND)
    r = await env.delete(env.seed.u, "not-a-uuid")
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    r = await env.http.delete(f"{URL}/{body['id']}")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"


async def test_edge_delete_while_pending_removes_row_and_raw_file(env: _Env) -> None:
    r = await env.upload(env.seed.u, TEXT_A, "A.txt")
    assert r.status_code == 202, r.text
    body = r.json()
    assert len(env.stored()) == 1
    assert (await env.delete(env.seed.u, body["id"])).status_code == 204
    assert await env.row(body["id"]) is None
    assert env.stored() == []
    assert (await env.chat(body["chat_id"])).document_id is None
    assert len(env.recorder.calls) == 1


async def test_error_failed_personal_document_can_be_deleted(env: _Env) -> None:
    env.real_runner()
    r = await env.upload(env.seed.u, (SEED / "Scanned_Notice.pdf").read_bytes(), "Notice.pdf")
    assert r.status_code == 202, r.text
    body = r.json()
    row = await env.row(body["id"])
    assert row is not None
    assert (row.status, row.error_message) == ("failed", NO_TEXT_LAYER_MESSAGE)
    assert (await env.delete(env.seed.u, body["id"])).status_code == 204
    assert await env.row(body["id"]) is None
    assert env.stored() == [] and env.index_ids(env.seed.u) == []
    assert (await env.chat(body["chat_id"])).document_id is None


async def test_delete_after_failed_replace_removes_both_versions_then_same_file_uploads_fresh(
    env: _Env,
) -> None:
    env.real_runner()
    u = env.seed.u
    first = await env.upload(u, (SEED / "HR_Leave_Policy_v1.pdf").read_bytes(), "Leave.pdf")
    assert first.status_code == 202, first.text
    scanned = (SEED / "Scanned_Notice.pdf").read_bytes()
    r2 = await env.upload(u, scanned, "Leave.pdf", form={"on_conflict": "replace"})
    assert r2.status_code == 202, r2.text
    v2 = await env.row(r2.json()["id"])
    assert v2 is not None and v2.status == "failed"
    old_chat = first.json()["chat_id"]
    assert str((await env.chat(old_chat)).document_id) == first.json()["id"]
    assert (await env.delete(u, first.json()["id"])).status_code == 204
    assert await env.row(first.json()["id"]) is None
    assert await env.row(v2.id) is None
    assert env.stored() == []
    assert (await env.chat(old_chat)).document_id is None
    r3 = await env.upload(u, scanned, "Leave.pdf")
    assert r3.status_code == 202, r3.text
    assert r3.json()["version"] == 1
    assert r3.json()["chat_id"] != old_chat


async def test_storage_failure_leaves_deleting_then_repeat_completes(env: _Env) -> None:
    env.real_runner()
    body = await _ready_upload(env, env.seed.u)
    env.storage.fail_deletes = 1
    r = await env.delete(env.seed.u, body["id"])
    assert_error(r, 500, "internal_error", INTERNAL)
    row = await env.row(body["id"])
    assert row is not None and row.status == "deleting"
    assert env.index_ids(env.seed.u) == []
    got = await env.http.get(f"/api/v1/chats/{body['chat_id']}", headers=env.h(env.seed.u))
    assert got.status_code == 200 and got.json()["document_status"] == "deleting"
    m = await env.post_message(env.seed.u, body["chat_id"])
    assert_error(m, 409, "document_deleted", DOCUMENT_DELETED_MESSAGE)
    again = await env.delete(env.seed.u, body["id"])
    assert again.status_code == 204
    assert await env.row(body["id"]) is None and env.stored() == []
    assert (await env.chat(body["chat_id"])).document_id is None


async def test_nfr_4_1_03_personal_delete_not_audited_logged_with_request_id(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    env.real_runner()
    text = f"{MARKER}\nAnother line of text for the file.\n".encode()
    r = await env.upload(env.seed.u, text, "Secret_Name.txt")
    assert r.status_code == 202, r.text
    doc_id = r.json()["id"]
    caplog.clear()
    caplog.set_level(logging.INFO)
    rid = str(uuid.uuid4())
    resp = await env.delete(env.seed.u, doc_id, {"X-Request-ID": rid})
    assert resp.status_code == 204
    assert await env.count(AuditLog) == 0
    done = [x for x in caplog.records if x.getMessage() == "document deleted"]
    assert len(done) == 1
    assert done[0].doc_id == doc_id  # type: ignore[attr-defined]
    assert getattr(done[0], "_ei_request_id") == resp.headers["X-Request-ID"]  # noqa: B009
    for x in caplog.records:
        assert "Secret_Name" not in str(x.__dict__) and MARKER not in str(x.__dict__)
        assert "Secret_Name" not in x.getMessage() and MARKER not in x.getMessage()


async def test_reupload_after_delete_gets_new_chat_old_chat_stays_read_only(env: _Env) -> None:
    first = await env.upload(env.seed.u, TEXT_A, "A.txt")
    assert first.status_code == 202, first.text
    assert (await env.delete(env.seed.u, first.json()["id"])).status_code == 204
    second = await env.upload(env.seed.u, TEXT_A, "A.txt")
    assert second.status_code == 202, second.text
    assert second.json()["version"] == 1
    assert second.json()["chat_id"] != first.json()["chat_id"]
    lst = (await env.http.get("/api/v1/chats?mode=upload", headers=env.h(env.seed.u))).json()
    by_id = {c["id"]: c["document_id"] for c in lst}
    assert by_id == {first.json()["chat_id"]: None, second.json()["chat_id"]: second.json()["id"]}
