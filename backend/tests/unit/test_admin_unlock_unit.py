"""Unit tests for 1.5.2 unlock pieces (no database)."""

import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import anyio
import jwt
import pytest
from pydantic import SecretStr

from app.core.config import Settings, get_settings
from app.core.errors import (
    ConflictError,
    ForbiddenError,
    InvalidCredentialsError,
    UnauthorizedError,
)
from app.core.logging import request_id_var
from app.core.scope import Scope
from app.core.security import (
    ADMIN_TOKEN_SCOPE,
    create_admin_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.models import User
from app.models.enums import AuditAction, UserRole
from app.repositories.audit_log import AuditLogRepository
from app.repositories.users import PasskeyFailure
from app.schemas.auth import AdminTokenOut
from app.services import admin_session
from app.services.admin_session import AdminSessionService
from app.services.auth import CurrentUser

PASSKEY = "first-admin-passkey"  # pragma: allowlist secret
PASSKEY2 = "second-admin-passkey"  # pragma: allowlist secret
OTHER_SECRET = "another-secret-that-is-at-least-32-chars-long"  # pragma: allowlist secret


class _Untouchable:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError("must not be touched")


class _FakeAudit:
    def __init__(self, exc: Exception | None = None) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.exc = exc

    async def record(self, *a: Any, **k: Any) -> object:
        self.calls.append((a, k))
        if self.exc:
            raise self.exc
        return object()

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected call {name}")


def _current(role: str = "admin", passkey_hash: str | None = None) -> CurrentUser:
    uid, oid = uuid.uuid4(), uuid.uuid4()
    user = User(
        id=uid,
        organization_id=oid,
        email="a@x.test",
        role=role,
        admin_passkey_hash=passkey_hash,
        password_hash="ph",  # pragma: allowlist secret
    )
    return CurrentUser(
        user=user, scope=Scope(organization_id=oid, user_id=uid, role=UserRole(role))
    )


class _FakeUsers:
    """Lockout bookkeeping stub (1.5.3): a wrong passkey is the first failure, reset succeeds."""

    async def record_passkey_failure(self, *a: Any, **k: Any) -> PasskeyFailure:
        return PasskeyFailure(1, None)

    async def reset_passkey_failures(self, *a: Any, **k: Any) -> bool:
        return True

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected call {name}")


def _service(audit: Any, settings: Settings | None = None) -> AdminSessionService:
    return AdminSessionService(_FakeUsers(), audit, settings or get_settings())  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _clear_settings() -> Any:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def verify_spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    real = verify_password

    def _spy(h: str, p: str) -> bool:
        calls.append(p)
        return real(h, p)

    monkeypatch.setattr(admin_session, "verify_password", _spy)
    return calls


def test_fr_1_5_02_create_admin_token_claims() -> None:
    settings = get_settings()
    u, o = uuid.uuid4(), uuid.uuid4()
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    token = create_admin_token(settings, user_id=u, organization_id=o, now=now)
    assert jwt.get_unverified_header(token)["alg"] == "HS256"
    claims = jwt.decode(
        token,
        settings.jwt_secret.get_secret_value(),
        algorithms=["HS256"],
        options={"verify_exp": False},
    )
    assert claims == {
        "sub": str(u),
        "org": str(o),
        "scope": "admin",
        "exp": int((now + timedelta(minutes=settings.admin_token_ttl_min)).timestamp()),
    }
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(token, OTHER_SECRET, algorithms=["HS256"], options={"verify_exp": False})
    assert ADMIN_TOKEN_SCOPE == "admin"


def test_admin_token_is_not_an_access_token() -> None:
    settings = get_settings()
    token = create_admin_token(settings, user_id=uuid.uuid4(), organization_id=uuid.uuid4())
    with pytest.raises(UnauthorizedError):
        decode_access_token(settings, token)


def test_admin_token_ttl_default_is_15(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ADMIN_TOKEN_TTL_MIN", raising=False)
    get_settings.cache_clear()
    assert get_settings().admin_token_ttl_min == 15


def test_admin_token_out_schema() -> None:
    schema = AdminTokenOut.model_json_schema()
    assert schema["required"] == ["admin_token", "expires_in"]
    assert schema["properties"]["admin_token"]["type"] == "string"
    assert schema["properties"]["expires_in"]["type"] == "integer"


async def test_ac_1_5_02_service_unlock_returns_admin_token() -> None:
    current = _current(passkey_hash=hash_password(PASSKEY))
    audit = _FakeAudit()
    settings = get_settings()
    reset = request_id_var.set("rid-123")
    try:
        out = await _service(audit).unlock(current, SecretStr(PASSKEY))
    finally:
        request_id_var.reset(reset)
    assert isinstance(out, AdminTokenOut)
    assert out.expires_in == settings.admin_token_ttl_min * 60
    claims = jwt.decode(
        out.admin_token, settings.jwt_secret.get_secret_value(), algorithms=["HS256"]
    )
    assert claims["sub"] == str(current.scope.user_id)
    assert claims["org"] == str(current.scope.organization_id)
    assert claims["scope"] == "admin"
    assert len(audit.calls) == 1
    args, kwargs = audit.calls[0]
    assert args[0] is current.scope
    assert args[1] == AuditAction.ADMIN_UNLOCK
    assert kwargs["request_id"] == "rid-123"
    assert kwargs.get("detail") in (None, {})


async def test_ac_1_5_02_service_wrong_passkey_raises_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audit = _FakeAudit()
    made: list[int] = []
    monkeypatch.setattr(admin_session, "create_admin_token", lambda *a, **k: made.append(1))
    with pytest.raises(InvalidCredentialsError) as exc:
        await _service(audit).unlock(
            _current(passkey_hash=hash_password(PASSKEY)), SecretStr(PASSKEY2)
        )
    assert exc.value.status_code == 401
    assert exc.value.code == "invalid_credentials"
    assert exc.value.message == "Incorrect passkey (4 attempts left)"
    assert exc.value.details == {"attempts_left": 4}
    assert len(audit.calls) == 1
    assert audit.calls[0][0][1] == AuditAction.ADMIN_UNLOCK_FAILED
    assert made == []


async def test_unlock_without_passkey_set_raises_conflict(verify_spy: list[str]) -> None:
    audit = _FakeAudit()
    with pytest.raises(ConflictError) as exc:
        await _service(audit).unlock(_current(passkey_hash=None), SecretStr(PASSKEY))
    assert exc.value.code == "conflict"
    assert exc.value.status_code == 409
    assert exc.value.message == "No admin passkey is set yet."
    assert verify_spy == []
    assert audit.calls == []


async def test_unlock_service_refuses_user_role(verify_spy: list[str]) -> None:
    audit = _FakeAudit()
    with pytest.raises(ForbiddenError) as exc:
        await _service(audit).unlock(_current("user", hash_password(PASSKEY)), SecretStr(PASSKEY))
    assert exc.value.code == "forbidden"
    assert exc.value.status_code == 403
    assert verify_spy == []
    assert audit.calls == []


async def test_unlock_audit_failure_returns_no_token() -> None:
    audit = _FakeAudit(RuntimeError("db down"))
    with pytest.raises(RuntimeError, match="db down"):
        await _service(audit).unlock(
            _current(passkey_hash=hash_password(PASSKEY)), SecretStr(PASSKEY)
        )


async def test_unlock_ttl_comes_from_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_TOKEN_TTL_MIN", "3")
    get_settings.cache_clear()
    settings = get_settings()
    t0 = int(time.time())
    out = await _service(_FakeAudit(), settings).unlock(
        _current(passkey_hash=hash_password(PASSKEY)), SecretStr(PASSKEY)
    )
    t1 = int(time.time())
    assert out.expires_in == 180
    exp = jwt.decode(out.admin_token, settings.jwt_secret.get_secret_value(), algorithms=["HS256"])[
        "exp"
    ]
    assert t0 + 180 - 1 <= exp <= t1 + 180 + 1


async def test_unlock_verifies_in_worker_thread_with_limiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []

    async def _run_sync(func: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append((func, args, kwargs))
        return func(*args)

    monkeypatch.setattr(anyio.to_thread, "run_sync", _run_sync)
    await _service(_FakeAudit()).unlock(
        _current(passkey_hash=hash_password(PASSKEY)), SecretStr(PASSKEY)
    )
    assert len(seen) == 1
    func, args, kwargs = seen[0]
    assert func is verify_password
    assert args[1] == PASSKEY
    assert kwargs["limiter"] is admin_session._PASSKEY_GATE
    assert isinstance(kwargs["limiter"], anyio.CapacityLimiter)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        SimpleNamespace(organization_id=uuid.uuid4(), user_id=uuid.uuid4(), role=UserRole.USER),
    ],
)
async def test_audit_record_rejects_non_scope(bad: Any) -> None:
    repo = AuditLogRepository(_Untouchable())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Scope"):
        await repo.record(bad, AuditAction.ADMIN_UNLOCK)
