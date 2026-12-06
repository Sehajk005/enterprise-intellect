"""GET /admin/documents against a real database (spec 2.5.1, B1-B10).

Fixtures follow test_admin_retry_db.py (copied, not imported). Rows are inserted directly.
"""

import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.security import create_access_token, create_admin_token, hash_password
from app.main import create_app
from app.models import Base, Document, Organization, User
from app.models.enums import UserRole
from app.schemas.documents import DocumentOut

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/admin/documents"
SCANNED_MSG = "This PDF has no readable text. Scanned PDFs aren't supported yet."
VALIDATION_MSG = "Some fields are missing or invalid."
UNLOCK_MSG = "Unlock Admin Mode to continue."
BASE_TIME = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

# (filename, category, status, scope) in creation order, oldest first.
ORG_A_ROWS = [
    ("HR_Leave_Policy.pdf", "HR", "ready", "kb"),
    ("IT_Security.docx", "IT", "processing", "kb"),
    ("Finance_Expenses.txt", "Finance", "pending", "kb"),
    ("Legal_NDA.pdf", "Legal", "failed", "kb"),
    ("Old_Policy.pdf", "HR", "superseded", "kb"),
    ("Going_Away.pdf", "General", "deleting", "kb"),
    ("100%_Report.txt", "General", "ready", "kb"),
    ("Plan_A.txt", "General", "ready", "kb"),
    ("PlanXA.txt", "General", "ready", "kb"),
    ("Admin_Personal.pdf", None, "ready", "personal-admin"),
    ("User_Notes.txt", None, "ready", "personal-user"),
]
LISTED_A = [
    r[0]
    for r in ORG_A_ROWS
    if r[3] == "kb" and r[2] in ("pending", "processing", "ready", "failed")
]


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    admin: User
    user: User
    admin_b: User


@dataclass
class _Env:
    http: httpx.AsyncClient
    sessions: async_sessionmaker[AsyncSession]
    seed: _Seed
    settings: Settings
    headers_a: dict[str, str]
    headers_b: dict[str, str]
    next_minute: int = 0

    async def add_doc(
        self,
        org: Organization,
        uploader: User,
        filename: str,
        category: str | None,
        status: str,
        scope: str = "kb",
        owner: User | None = None,
    ) -> None:
        self.next_minute += 1
        doc = Document(
            organization_id=org.id,
            scope="kb" if scope == "kb" else "personal",
            owner_user_id=None if scope == "kb" else owner.id if owner else uploader.id,
            uploaded_by=uploader.id,
            filename=filename,
            mime_type="application/octet-stream",
            size_bytes=10,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            category=category,
            status=status,
            namespace="ns",
            raw_path=f"raw-{uuid.uuid4().hex}",
            error_message=SCANNED_MSG if status == "failed" else None,
        )
        doc.created_at = BASE_TIME + timedelta(minutes=self.next_minute)
        async with self.sessions() as s:
            s.add(doc)
            await s.commit()

    async def get(
        self, params: dict[str, Any] | str = "", headers: dict[str, str] | None = None
    ) -> httpx.Response:
        return await self.http.get(
            URL, params=params, headers=self.headers_a if headers is None else headers
        )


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
) -> AsyncIterator[_Env]:
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    settings = get_settings()
    app = create_app()
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            e = _Env(
                http=client,
                sessions=sessions,
                seed=seeded,
                settings=settings,
                headers_a=_token_headers(settings, seeded.admin, UserRole.ADMIN),
                headers_b=_token_headers(settings, seeded.admin_b, UserRole.ADMIN),
            )
            for name, category, status, scope in ORG_A_ROWS:
                if scope == "kb":
                    await e.add_doc(seeded.org_a, seeded.admin, name, category, status)
                elif scope == "personal-admin":
                    await e.add_doc(
                        seeded.org_a, seeded.admin, name, category, status, "personal", seeded.admin
                    )
                else:
                    await e.add_doc(
                        seeded.org_a, seeded.user, name, category, status, "personal", seeded.user
                    )
            await e.add_doc(seeded.org_b, seeded.admin_b, "OrgB_Handbook.pdf", "HR", "ready")
            yield e
    finally:
        await app.state.db_engine.dispose()


def names(r: httpx.Response) -> list[str]:
    assert r.status_code == 200, r.text
    return [i["filename"] for i in r.json()["items"]]


# -- B1 --------------------------------------------------------------------------------------------
async def test_ac_2_5_01_default_list_returns_listed_kb_rows_newest_first(env: _Env) -> None:
    r = await env.get()
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 7
    assert (body["page"], body["page_size"]) == (1, 20)
    assert [i["filename"] for i in body["items"]] == list(reversed(LISTED_A))
    for item in body["items"]:
        assert set(item) == set(DocumentOut.model_fields)
        assert item["scope"] == "kb"
        assert item["uploaded_by_email"] == env.seed.admin.email
        assert item["chat_id"] is None
    text = r.text
    for key in ("content_hash", "raw_path", "namespace", "owner_user_id"):
        assert key not in text
    assert "OrgB_Handbook" not in text
    for gone in ("Old_Policy", "Going_Away", "Admin_Personal", "User_Notes"):
        assert gone not in text


# -- B2 --------------------------------------------------------------------------------------------
async def test_ac_2_5_01_search_is_case_insensitive_substring_on_filename(env: _Env) -> None:
    for q in ("policy", "  POLICY  "):
        r = await env.get({"q": q})
        assert names(r) == ["HR_Leave_Policy.pdf"]
        assert r.json()["total"] == 1


# -- B3 --------------------------------------------------------------------------------------------
async def test_ac_2_5_01_search_treats_like_wildcards_literally(env: _Env) -> None:
    assert names(await env.get({"q": "100%"})) == ["100%_Report.txt"]
    assert names(await env.get({"q": "n_A"})) == ["Plan_A.txt"]
    assert names(await env.get({"q": "%"})) == ["100%_Report.txt"]


# -- B4 --------------------------------------------------------------------------------------------
async def test_ac_2_5_01_category_filter(env: _Env) -> None:
    assert names(await env.get({"category": "HR"})) == ["HR_Leave_Policy.pdf"]
    assert sorted(names(await env.get({"category": "General"}))) == sorted(
        ["100%_Report.txt", "Plan_A.txt", "PlanXA.txt"]
    )


# -- B5 --------------------------------------------------------------------------------------------
async def test_ac_2_5_01_status_filter_each_value(env: _Env) -> None:
    expected = {
        "pending": ["Finance_Expenses.txt"],
        "processing": ["IT_Security.docx"],
        "ready": ["PlanXA.txt", "Plan_A.txt", "100%_Report.txt", "HR_Leave_Policy.pdf"],
        "failed": ["Legal_NDA.pdf"],
    }
    for status, want in expected.items():
        r = await env.get({"status": status})
        assert names(r) == want
        assert r.json()["total"] == len(want)
    failed = (await env.get({"status": "failed"})).json()["items"][0]
    assert failed["error_message"] == SCANNED_MSG


# -- B6 --------------------------------------------------------------------------------------------
async def test_ac_2_5_01_filters_combine_with_and(env: _Env) -> None:
    r = await env.get({"q": "plan", "category": "General", "status": "ready"})
    assert sorted(names(r)) == ["PlanXA.txt", "Plan_A.txt"]
    r2 = await env.get({"q": "policy", "category": "IT"})
    assert r2.status_code == 200
    assert r2.json()["items"] == [] and r2.json()["total"] == 0


# -- B7 --------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "params",
    [
        {"status": "superseded"},
        {"status": "deleting"},
        {"category": "Marketing"},
        {"page": 0},
        {"page": 10001},
        {"page_size": 0},
        {"page_size": 101},
        {"q": "x" * 201},
    ],
)
async def test_fr_2_5_01_invalid_params_get_422_validation_error(
    env: _Env, params: dict[str, Any]
) -> None:
    r = await env.get(params)
    assert r.status_code == 422, r.text
    err = r.json()["error"]
    assert err["code"] == "validation_error"
    assert err["message"] == VALIDATION_MSG
    assert err["details"]["fields"]
    assert err["request_id"] == r.headers["X-Request-ID"]


# -- B8 --------------------------------------------------------------------------------------------
async def test_fr_2_5_01_paging_and_scope_isolation(env: _Env) -> None:
    for i in range(25):
        await env.add_doc(env.seed.org_a, env.seed.admin, f"Extra_{i:02d}.txt", "IT", "ready")
    p1 = (await env.get({"page": 1})).json()
    p2 = (await env.get({"page": 2})).json()
    p3 = (await env.get({"page": 3})).json()
    assert len(p1["items"]) == 20 and p1["total"] == 32
    assert len(p2["items"]) == 12 and p2["total"] == 32
    assert p3["items"] == [] and p3["total"] == 32
    ids1 = [i["id"] for i in p1["items"]]
    ids2 = [i["id"] for i in p2["items"]]
    assert not set(ids1) & set(ids2)
    full = (await env.get({"page_size": 100})).json()
    assert [i["id"] for i in full["items"]] == ids1 + ids2
    small = (await env.get({"page": 1, "page_size": 5})).json()
    assert len(small["items"]) == 5 and small["page_size"] == 5
    hostile = await env.get(
        {"scope": "personal", "organization_id": str(env.seed.org_b.id), "namespace": "x"}
    )
    assert hostile.status_code == 200
    assert [i["id"] for i in hostile.json()["items"]] == ids1
    assert hostile.json()["total"] == 32
    assert "OrgB_Handbook" not in hostile.text
    assert names(await env.get(headers=env.headers_b)) == ["OrgB_Handbook.pdf"]


# -- B9 --------------------------------------------------------------------------------------------
async def test_list_requires_admin_session(env: _Env) -> None:
    no_auth = await env.http.get(URL)
    assert no_auth.status_code == 401
    assert no_auth.json()["error"]["code"] == "unauthorized"
    user_access = create_access_token(
        env.settings,
        user_id=env.seed.user.id,
        organization_id=env.seed.org_a.id,
        role=UserRole.USER,
    )
    cases = [
        {"Authorization": f"Bearer {user_access}", "X-Admin-Token": env.headers_a["X-Admin-Token"]},
        {"Authorization": env.headers_a["Authorization"]},
        {
            "Authorization": env.headers_a["Authorization"],
            "X-Admin-Token": env.headers_b["X-Admin-Token"],
        },
    ]
    for headers in cases:
        r = await env.get(headers=headers)
        assert r.status_code == 403, r.text
        err = r.json()["error"]
        assert err["code"] == "admin_session_required"
        assert err["message"] == UNLOCK_MSG
        assert ".pdf" not in r.text and ".txt" not in r.text


# -- B10 -------------------------------------------------------------------------------------------
async def test_list_logs_no_search_term_or_filenames(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    assert (await env.get({"q": "Zebra quartz 7731"})).status_code == 200
    assert (await env.get()).status_code == 200
    for rec in caplog.records:
        hay = logging.Formatter().format(rec) + repr(vars(rec))
        assert "Zebra quartz 7731" not in hay
        assert not any(name in hay for name in LISTED_A)
