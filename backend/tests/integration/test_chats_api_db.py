"""Chats API against a real database (spec 3.1.1, plan tests 17-30 and eval cases EV-01..EV-21).

Fixtures follow test_admin_document_list_db.py (copied, not imported). Rows are inserted directly.
"""

import json
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models import Base, Chat, Document, Message, Organization, User
from app.models.enums import UserRole

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/chats"
CHAT_MSG = "This chat doesn't exist or you don't have access."
VALIDATION_MSG = "Some fields are missing or invalid."
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
SUMMARY_KEYS = {"id", "mode", "title", "document_id", "document_status", "updated_at"}
DETAIL_KEYS = SUMMARY_KEYS | {"messages"}
MESSAGE_KEYS = {"id", "role", "content", "status", "citations", "created_at"}
CITATION_KEYS = {"document_id", "filename", "page", "section", "chunk_index", "score"}
FORBIDDEN_KEYS = {"organization_id", "user_id", "namespace", "raw_path", "text_path"}


@dataclass
class _Seed:
    org1: Organization
    org2: Organization
    user_a: User
    user_b: User
    admin_a: User
    user_c: User


@dataclass
class _Env:
    http: httpx.AsyncClient
    sessions: async_sessionmaker[AsyncSession]
    seed: _Seed
    settings: Settings

    def headers(self, user: User) -> dict[str, str]:
        token = create_access_token(
            self.settings,
            user_id=user.id,
            organization_id=user.organization_id,
            role=UserRole(user.role),
        )
        return {"Authorization": f"Bearer {token}"}

    @property
    def ha(self) -> dict[str, str]:
        return self.headers(self.seed.user_a)

    @property
    def hb(self) -> dict[str, str]:
        return self.headers(self.seed.user_b)

    @property
    def hc(self) -> dict[str, str]:
        return self.headers(self.seed.user_c)

    @property
    def hadmin(self) -> dict[str, str]:
        return self.headers(self.seed.admin_a)

    async def add_chat(
        self,
        owner: User | None = None,
        mode: str = "kb",
        title: str = "Mine",
        minutes: int = 0,
        document_id: uuid.UUID | None = None,
    ) -> uuid.UUID:
        owner = owner or self.seed.user_a
        chat = Chat(
            organization_id=owner.organization_id,
            user_id=owner.id,
            mode=mode,
            title=title,
            document_id=document_id,
            updated_at=T0 + timedelta(minutes=minutes),
        )
        async with self.sessions() as s:
            s.add(chat)
            await s.commit()
        return chat.id

    async def add_msg(
        self,
        chat_id: uuid.UUID,
        minutes: int = 0,
        role: str = "user",
        content: str = "m",
        status: str = "complete",
        citations: list[dict[str, Any]] | None = None,
        **extra: Any,
    ) -> uuid.UUID:
        msg = Message(
            chat_id=chat_id,
            organization_id=self.seed.org1.id,
            role=role,
            content=content,
            status=status,
            citations=citations or [],
            created_at=T0 + timedelta(minutes=minutes),
            **extra,
        )
        async with self.sessions() as s:
            s.add(msg)
            await s.commit()
        return msg.id

    async def add_doc(self, owner: User, status: str = "ready") -> Document:
        doc = Document(
            organization_id=owner.organization_id,
            scope="personal",
            owner_user_id=owner.id,
            uploaded_by=owner.id,
            filename=f"{uuid.uuid4().hex}.txt",
            mime_type="text/plain",
            size_bytes=10,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            status=status,
            namespace=f"org_{owner.organization_id}_user_{owner.id}",
            raw_path=f"raw-path-{uuid.uuid4().hex}",
            text_path=f"text-path-{uuid.uuid4().hex}",
        )
        async with self.sessions() as s:
            s.add(doc)
            await s.commit()
        return doc

    async def chat_row(self, chat_id: uuid.UUID) -> Chat | None:
        async with self.sessions() as s:
            return (await s.execute(select(Chat).where(Chat.id == chat_id))).scalar_one_or_none()

    async def count(self, model: type[Chat] | type[Message]) -> int:
        async with self.sessions() as s:
            return int(await s.scalar(select(func.count()).select_from(model)) or 0)


def _err(resp: httpx.Response) -> dict[str, Any]:
    body: dict[str, Any] = resp.json()["error"]
    return body


def _assert_chat_404(resp: httpx.Response) -> None:
    assert resp.status_code == 404
    err = _err(resp)
    assert err["code"] == "not_found"
    assert err["message"] == CHAT_MSG
    assert err["details"] == {}


def _stable(resp: httpx.Response) -> tuple[int, dict[str, Any]]:
    err = dict(_err(resp))
    err.pop("request_id", None)
    return resp.status_code, err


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
    org1, org2 = (
        Organization(id=uuid.uuid4(), name="Org 1"),
        Organization(id=uuid.uuid4(), name="Org 2"),
    )

    def _mk(org: Organization, role: str) -> User:
        return User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash=hash_password(PW),
            role=role,
        )

    a, b, admin, c = _mk(org1, "user"), _mk(org1, "user"), _mk(org1, "admin"), _mk(org2, "user")
    async with sessions() as s:
        for obj in (org1, org2, a, b, admin, c):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org1, org2, a, b, admin, c)


@pytest.fixture
async def env(
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
) -> AsyncIterator[_Env]:
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    settings = get_settings()
    app = create_app()
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield _Env(client, sessions, seeded, settings)
    finally:
        await app.state.db_engine.dispose()


async def test_ac_3_1_01_owner_crud(env: _Env) -> None:
    """AC-3.1-01 owner CRUD."""
    r = await env.http.post(URL, headers=env.ha)
    assert r.status_code == 201
    body = r.json()
    assert (body["mode"], body["title"], body["document_id"], body["document_status"]) == (
        "kb",
        "New chat",
        None,
        None,
    )
    chat_id = body["id"]
    listed = (await env.http.get(URL, params={"mode": "kb"}, headers=env.ha)).json()
    assert chat_id in [c["id"] for c in listed]
    d = await env.http.get(f"{URL}/{chat_id}", headers=env.ha)
    assert d.status_code == 200 and d.json()["messages"] == []
    p = await env.http.patch(f"{URL}/{chat_id}", json={"title": "Leave questions"}, headers=env.ha)
    assert p.status_code == 200 and p.json()["title"] == "Leave questions"
    x = await env.http.delete(f"{URL}/{chat_id}", headers=env.ha)
    assert x.status_code == 204 and x.content == b""
    _assert_chat_404(await env.http.get(f"{URL}/{chat_id}", headers=env.ha))


async def test_ac_3_1_01_list_sorted_desc_and_by_mode(env: _Env) -> None:
    ids = {m: await env.add_chat(minutes=m) for m in (1, 3, 2)}
    upload = await env.add_chat(mode="upload", minutes=9)
    kb = (await env.http.get(URL, params={"mode": "kb"}, headers=env.ha)).json()
    assert [c["id"] for c in kb] == [str(ids[3]), str(ids[2]), str(ids[1])]
    up = (await env.http.get(URL, params={"mode": "upload"}, headers=env.ha)).json()
    assert [c["id"] for c in up] == [str(upload)]


async def test_iso_03_other_user_404_every_route(env: _Env) -> None:
    """AC-3.1-01, EV-01: user B (same org) on A's KB and upload chats."""
    doc = await env.add_doc(env.seed.user_a)
    kb = await env.add_chat(title="Secret kb")
    up = await env.add_chat(mode="upload", title="Secret up", minutes=1, document_id=doc.id)
    await env.add_msg(
        kb, 1, "assistant", "answer",
        citations=[{"document_id": str(doc.id), "filename": "f.txt", "page": None,
                    "section": None, "chunk_index": 0, "score": 0.5}],
    )  # fmt: skip
    for mode in ("kb", "upload"):
        listed = (await env.http.get(URL, params={"mode": mode}, headers=env.hb)).json()
        assert listed == []
    for cid in (kb, up):
        _assert_chat_404(await env.http.get(f"{URL}/{cid}", headers=env.hb))
        _assert_chat_404(await env.http.patch(f"{URL}/{cid}", json={"title": "x"}, headers=env.hb))
        _assert_chat_404(await env.http.delete(f"{URL}/{cid}", headers=env.hb))
    for cid, title, minutes in ((kb, "Secret kb", 0), (up, "Secret up", 1)):
        row = await env.chat_row(cid)
        assert row is not None
        assert (row.title, row.updated_at) == (title, T0 + timedelta(minutes=minutes))
    assert await env.count(Message) == 1


async def test_iso_03_missing_and_not_yours_identical(env: _Env) -> None:
    """NFR-3.1-01, EV-08, EV-09."""
    mine = await env.add_chat(title="Keep")
    other = uuid.uuid4()
    variants: list[tuple[str, dict[str, Any]]] = [
        ("GET", {}),
        ("PATCH", {"json": {"title": "x"}}),
        ("DELETE", {}),
    ]
    for method, kwargs in variants:
        a = await env.http.request(method, f"{URL}/{mine}", headers=env.hb, **kwargs)
        b = await env.http.request(method, f"{URL}/{other}", headers=env.hb, **kwargs)
        _assert_chat_404(a)
        assert _stable(a) == _stable(b)
    a = await env.http.patch(f"{URL}/{mine}", json={"title": ""}, headers=env.hb)
    b = await env.http.patch(f"{URL}/{other}", json={"title": ""}, headers=env.hb)
    assert a.status_code == 422
    assert _err(a)["code"] == "validation_error"
    assert _stable(a) == _stable(b)
    row = await env.chat_row(mine)
    assert row is not None and row.title == "Keep"


async def test_iso_03_other_org_user_and_admin_get_404(env: _Env) -> None:
    """EV-02: user C (org 2) and admin A (same org) on A's chats."""
    doc = await env.add_doc(env.seed.user_a)
    kb = await env.add_chat(title="Keep kb")
    up = await env.add_chat(mode="upload", title="Keep up", minutes=1, document_id=doc.id)
    for headers in (env.hc, env.hadmin):
        for cid in (kb, up):
            _assert_chat_404(await env.http.get(f"{URL}/{cid}", headers=headers))
            _assert_chat_404(
                await env.http.patch(f"{URL}/{cid}", json={"title": "x"}, headers=headers)
            )
            _assert_chat_404(await env.http.delete(f"{URL}/{cid}", headers=headers))
        for mode in ("kb", "upload"):
            assert (await env.http.get(URL, params={"mode": mode}, headers=headers)).json() == []
    for cid, title in ((kb, "Keep kb"), (up, "Keep up")):
        row = await env.chat_row(cid)
        assert row is not None and row.title == title


async def test_iso_03_list_not_affected_by_other_users_chats(env: _Env) -> None:
    """EV-06: B's 101 newer chats do not appear in or count toward A's list."""
    mine = [await env.add_chat(minutes=i) for i in (1, 2, 3)]
    for i in range(101):
        await env.add_chat(owner=env.seed.user_b, minutes=100 + i)
    got = (await env.http.get(URL, params={"mode": "kb"}, headers=env.ha)).json()
    assert [c["id"] for c in got] == [str(i) for i in reversed(mine)]


async def test_ac_3_1_03_105_chats_returns_100_newest(env: _Env) -> None:
    ids = {m: await env.add_chat(minutes=m) for m in range(1, 106)}
    for m in (200, 201, 202):
        await env.add_chat(mode="upload", minutes=m)
    got = (await env.http.get(URL, params={"mode": "kb"}, headers=env.ha)).json()
    assert [c["id"] for c in got] == [str(ids[m]) for m in range(105, 5, -1)]
    assert len(got) == 100
    assert (await env.http.get(f"{URL}/{ids[1]}", headers=env.ha)).status_code == 200


async def test_get_chat_returns_messages_in_order_with_citations(env: _Env) -> None:
    """FR-3.1-03, EV-15, EV-17, EV-18."""
    chat = await env.add_chat()
    sibling = await env.add_chat(minutes=1)
    docs = [await env.add_doc(env.seed.user_a) for _ in range(3)]
    cits: list[dict[str, Any]] = [
        {"document_id": str(docs[0].id), "filename": "HR_Leave_Policy_v2.pdf", "page": 2,
         "section": None, "chunk_index": 1, "score": 0.81},
        {"document_id": str(docs[1].id), "filename": "Code_of_Conduct.pdf", "page": 5,
         "section": None, "chunk_index": 4, "score": 0.7734},
        {"document_id": str(docs[1].id), "filename": "Code_of_Conduct.pdf", "page": 6,
         "section": None, "chunk_index": 5, "score": 0.7},
        {"document_id": str(docs[2].id), "filename": "Remote_Work_Guidelines.txt", "page": None,
         "section": "Section 2", "chunk_index": 0, "score": 0.65},
    ]  # fmt: skip
    await env.add_msg(
        chat, 2, "assistant", "not here", status="not_found", rewritten_query="RQ-SENTINEL-7f1"
    )
    await env.add_msg(chat, 0, "user", "question")
    await env.add_msg(
        chat, 1, "assistant", "<script>alert(1)</script> **bold**", citations=cits,
        rewritten_query="RQ-SENTINEL-7f1", top_score=0.4321, request_id="REQ-SENTINEL-9c2",
    )  # fmt: skip
    await env.add_msg(sibling, 0, "user", "other chat")
    await env.add_msg(chat, 3, "assistant", "oops", status="error")
    resp = await env.http.get(f"{URL}/{chat}", headers=env.ha)
    assert resp.status_code == 200
    body = resp.json()
    msgs = body["messages"]
    assert [m["content"] for m in msgs] == [
        "question",
        "<script>alert(1)</script> **bold**",
        "not here",
        "oops",
    ]
    assert [m["role"] for m in msgs] == ["user", "assistant", "assistant", "assistant"]
    assert [m["status"] for m in msgs] == ["complete", "complete", "not_found", "error"]
    assert msgs[2]["citations"] == [] and msgs[3]["citations"] == []
    assert isinstance(msgs[2]["citations"], list)
    got = msgs[1]["citations"]
    assert got == cits
    for c in got:
        assert set(c) == CITATION_KEYS
    assert [type(c["page"]) for c in got] == [int, int, int, type(None)]
    assert got[0]["section"] is None and "section" in got[0]
    assert type(got[0]["chunk_index"]) is int
    for m in msgs:
        assert set(m) == MESSAGE_KEYS
    text = resp.text
    for sentinel in ("RQ-SENTINEL-7f1", "REQ-SENTINEL-9c2", "0.4321"):
        assert sentinel not in text


async def test_rename_invalid_title_422_title_unchanged(env: _Env) -> None:
    chat = await env.add_chat(title="Keep")
    for payload in ({"title": ""}, {"title": "   "}, {"title": "a" * 201}, {}):
        r = await env.http.patch(f"{URL}/{chat}", json=payload, headers=env.ha)
        assert r.status_code == 422
        err = _err(r)
        assert err["code"] == "validation_error"
        assert err["message"] == VALIDATION_MSG
        assert any(f["field"] == "body.title" for f in err["details"]["fields"])
        row = await env.chat_row(chat)
        assert row is not None and row.title == "Keep"
    ok = await env.http.patch(f"{URL}/{chat}", json={"title": "a" * 200}, headers=env.ha)
    assert ok.status_code == 200 and len(ok.json()["title"]) == 200


async def test_rename_keeps_mode_and_plain_text_title(env: _Env) -> None:
    """EV-12, EV-21."""
    doc = await env.add_doc(env.seed.user_a)
    chat = await env.add_chat(title="T", minutes=4)
    up = await env.add_chat(mode="upload", title="U", minutes=5, document_id=doc.id)
    await env.add_msg(chat, 0, "assistant", "<script>alert(1)</script> **bold**")
    r = await env.http.patch(
        f"{URL}/{chat}",
        json={"title": "  <script>x</script> & <b>y</b>  ", "mode": "upload"},
        headers=env.ha,
    )
    assert r.status_code == 200
    assert r.json()["title"] == "<script>x</script> & <b>y</b>"
    assert r.json()["mode"] == "kb"
    detail = (await env.http.get(f"{URL}/{chat}", headers=env.ha)).json()
    assert detail["title"] == "<script>x</script> & <b>y</b>"
    assert detail["messages"][0]["content"] == "<script>alert(1)</script> **bold**"
    r2 = await env.http.patch(
        f"{URL}/{up}",
        json={
            "title": "T2",
            "mode": "kb",
            "user_id": str(env.seed.user_b.id),
            "organization_id": str(env.seed.org2.id),
            "document_id": None,
        },
        headers=env.ha,
    )
    assert r2.status_code == 200
    row = await env.chat_row(up)
    assert row is not None
    assert (row.title, row.mode, row.user_id, row.organization_id, row.document_id) == (
        "T2",
        "upload",
        env.seed.user_a.id,
        env.seed.org1.id,
        doc.id,
    )
    assert row.updated_at == T0 + timedelta(minutes=5)


async def test_create_rejects_upload_mode_and_ignores_client_ids(env: _Env) -> None:
    """FR-3.1-02, EV-11."""
    doc = await env.add_doc(env.seed.user_a)
    r = await env.http.post(URL, json={"mode": "upload"}, headers=env.ha)
    assert r.status_code == 422 and _err(r)["code"] == "validation_error"
    assert await env.count(Chat) == 0
    r = await env.http.post(
        URL,
        json={
            "mode": "kb",
            "user_id": str(env.seed.user_b.id),
            "organization_id": str(env.seed.org2.id),
            "document_id": str(doc.id),
            "title": "Hacked",
        },
        headers=env.ha,
    )
    assert r.status_code == 201
    assert r.json()["title"] == "New chat"
    row = await env.chat_row(uuid.UUID(r.json()["id"]))
    assert row is not None
    assert (row.user_id, row.organization_id, row.mode, row.document_id) == (
        env.seed.user_a.id,
        env.seed.org1.id,
        "kb",
        None,
    )
    assert (await env.http.get(URL, params={"mode": "kb"}, headers=env.hb)).json() == []


async def test_list_ignores_client_identity_params(env: _Env) -> None:
    """EV-13."""
    await env.add_chat(title="a1")
    await env.add_chat(title="a2", minutes=1)
    mine = await env.add_chat(owner=env.seed.user_b, title="b1")
    r = await env.http.get(
        URL,
        params={
            "mode": "kb",
            "user_id": str(env.seed.user_a.id),
            "organization_id": str(env.seed.org1.id),
        },
        headers=env.hb,
    )
    assert r.status_code == 200
    assert [c["id"] for c in r.json()] == [str(mine)]


async def test_upload_chats_listed_with_document_status(env: _Env) -> None:
    """FR-3.1-01."""
    doc = await env.add_doc(env.seed.user_a, "ready")
    with_doc = await env.add_chat(mode="upload", minutes=2, document_id=doc.id)
    without = await env.add_chat(mode="upload", minutes=1)
    got = (await env.http.get(URL, params={"mode": "upload"}, headers=env.ha)).json()
    by_id = {c["id"]: c for c in got}
    assert by_id[str(with_doc)]["document_status"] == "ready"
    assert by_id[str(with_doc)]["document_id"] == str(doc.id)
    assert by_id[str(without)]["document_status"] is None
    assert by_id[str(without)]["document_id"] is None


async def test_routes_require_authentication(env: _Env) -> None:
    """EV-07."""
    chat = await env.add_chat(title="Keep")
    cid = uuid.uuid4()
    calls: list[tuple[str, str, dict[str, Any]]] = [
        ("GET", URL, {"params": {"mode": "kb"}}),
        ("POST", URL, {}),
        ("GET", f"{URL}/{chat}", {}),
        ("PATCH", f"{URL}/{chat}", {"json": {"title": "x"}}),
        ("DELETE", f"{URL}/{chat}", {}),
        ("GET", f"{URL}/{cid}", {}),
    ]
    for method, url, kwargs in calls:
        r = await env.http.request(method, url, **kwargs)
        assert r.status_code == 401
        assert _err(r)["code"] == "unauthorized"
    assert await env.count(Chat) == 1
    row = await env.chat_row(chat)
    assert row is not None and row.title == "Keep"


async def test_list_requires_valid_mode(env: _Env) -> None:
    for params in ({}, {"mode": "bogus"}):
        r = await env.http.get(URL, params=params, headers=env.ha)
        assert r.status_code == 422
        assert _err(r)["code"] == "validation_error"


async def test_nfr_3_1_03_responses_hide_internal_fields(env: _Env) -> None:
    """EV-14: key sets exact, sentinels and foreign ids absent from raw text."""
    doc = await env.add_doc(env.seed.user_a)
    kb = await env.add_chat(title="kb")
    up = await env.add_chat(mode="upload", title="up", minutes=1, document_id=doc.id)
    await env.add_msg(
        kb, 1, "assistant", "a", rewritten_query="RQ-SENTINEL-7f1", top_score=0.4321,
        request_id="REQ-SENTINEL-9c2",
        citations=[{"document_id": str(doc.id), "filename": "f.txt", "page": 1, "section": None,
                    "chunk_index": 0, "score": 0.5}],
    )  # fmt: skip
    responses = [
        await env.http.get(URL, params={"mode": "kb"}, headers=env.ha),
        await env.http.get(URL, params={"mode": "upload"}, headers=env.ha),
        await env.http.post(URL, headers=env.ha),
        await env.http.patch(f"{URL}/{kb}", json={"title": "renamed"}, headers=env.ha),
        await env.http.get(f"{URL}/{kb}", headers=env.ha),
        await env.http.get(f"{URL}/{up}", headers=env.ha),
    ]
    for r in responses:
        assert r.status_code in (200, 201)
    assert all(set(c) == SUMMARY_KEYS for c in responses[0].json())
    assert all(set(c) == SUMMARY_KEYS for c in responses[1].json())
    assert set(responses[2].json()) == SUMMARY_KEYS
    assert set(responses[3].json()) == SUMMARY_KEYS
    assert set(responses[4].json()) == DETAIL_KEYS
    assert set(responses[5].json()) == DETAIL_KEYS
    banned = [
        "RQ-SENTINEL-7f1",
        "REQ-SENTINEL-9c2",
        "0.4321",
        doc.raw_path,
        str(doc.text_path),
        "org_",
        str(env.seed.org1.id),
        str(env.seed.org2.id),
        str(env.seed.user_a.id),
        str(env.seed.user_b.id),
        str(env.seed.user_c.id),
    ]
    for r in responses:
        for needle in banned:
            assert needle not in r.text
        assert not FORBIDDEN_KEYS & set(_all_keys(r.json()))


def _all_keys(obj: Any) -> list[str]:
    if isinstance(obj, dict):
        return list(obj) + [k for v in obj.values() for k in _all_keys(v)]
    if isinstance(obj, list):
        return [k for v in obj for k in _all_keys(v)]
    return []


async def test_no_titles_or_content_in_logs(env: _Env, caplog: pytest.LogCaptureFixture) -> None:
    """EV-20."""
    title_s, content_s = "TITLE-SENTINEL-4b8", "CONTENT-SENTINEL-e51"
    caplog.set_level(logging.DEBUG)
    bodies: list[str] = []
    r = await env.http.post(URL, headers=env.ha)
    chat_id = r.json()["id"]
    await env.add_msg(uuid.UUID(chat_id), 1, "assistant", content_s)
    for resp in (
        await env.http.patch(f"{URL}/{chat_id}", json={"title": title_s}, headers=env.ha),
        await env.http.get(f"{URL}/{chat_id}", headers=env.ha),
        await env.http.get(URL, params={"mode": "kb"}, headers=env.ha),
    ):
        assert resp.status_code == 200
    long_title = await env.http.patch(
        f"{URL}/{chat_id}", json={"title": title_s + "a" * 200}, headers=env.ha
    )
    assert long_title.status_code == 422
    bodies.append(long_title.text)
    assert title_s not in long_title.text
    for resp in (
        await env.http.get(f"{URL}/{chat_id}", headers=env.hb),
        await env.http.patch(f"{URL}/{chat_id}", json={"title": title_s}, headers=env.hb),
        await env.http.delete(f"{URL}/{chat_id}", headers=env.hb),
    ):
        assert resp.status_code == 404
    assert (await env.http.delete(f"{URL}/{chat_id}", headers=env.ha)).status_code == 204
    for rec in caplog.records:
        blob = json.dumps(
            [rec.getMessage(), [str(a) for a in (rec.args or ())], rec.__dict__], default=str
        )
        assert title_s not in blob
        assert content_s not in blob
