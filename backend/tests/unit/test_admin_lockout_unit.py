"""Unit tests for 1.5.3 lockout and rate limit (no database)."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.params import Depends as DependsParam
from pydantic import SecretStr
from starlette.requests import Request

from app.api.v1 import admin_session as admin_session_module
from app.core.clock import utc_now
from app.core.config import get_settings
from app.core.deps import require_admin_role
from app.core.errors import (
    AdminLockedError,
    ConflictError,
    ForbiddenError,
    InvalidCredentialsError,
    PasskeyRejectedError,
    RateLimitedError,
)
from app.core.rate_limit import UNLOCK_RATE_LIMIT, limit_unlock_attempts, limiter
from app.core.scope import Scope
from app.core.security import hash_password, verify_password
from app.models import User
from app.models.enums import AuditAction, UserRole
from app.repositories.users import PasskeyFailure, UserRepository
from app.schemas.auth import AdminTokenOut
from app.services import admin_session
from app.services.admin_session import AdminSessionService
from app.services.auth import CurrentUser

URL = "/api/v1/admin/unlock"
PASSKEY = "first-admin-passkey"  # pragma: allowlist secret
PASSKEY2 = "second-admin-passkey"  # pragma: allowlist secret
T0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
LOCKED_MSG = "Admin Mode is locked for 15 minutes."


_ONE_FAILURE = PasskeyFailure(1, None)


class _Untouchable:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError("must not be touched")


class _FakeUsers:
    def __init__(
        self,
        order: list[Any],
        failure: PasskeyFailure | None = _ONE_FAILURE,
        reset: bool = True,
    ) -> None:
        self.order = order
        self.failure = failure
        self.reset = reset
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    async def record_passkey_failure(self, *a: Any, **k: Any) -> PasskeyFailure | None:
        self.calls.append(("record_passkey_failure", a, k))
        self.order.append("record_passkey_failure")
        return self.failure

    async def reset_passkey_failures(self, *a: Any, **k: Any) -> bool:
        self.calls.append(("reset_passkey_failures", a, k))
        self.order.append("reset_passkey_failures")
        return self.reset

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected call {name}")


class _FakeAudit:
    def __init__(self, order: list[Any]) -> None:
        self.order = order
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def record(self, *a: Any, **k: Any) -> object:
        self.calls.append((a, k))
        self.order.append(("audit", a[1]))
        return object()

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected call {name}")


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _current(
    role: str = "admin",
    passkey_hash: str | None = None,
    locked_until: datetime | None = None,
    attempts: int = 0,
) -> CurrentUser:
    uid, oid = uuid.uuid4(), uuid.uuid4()
    user = User(
        id=uid,
        organization_id=oid,
        email="a@x.test",
        role=role,
        admin_passkey_hash=passkey_hash,
        password_hash="ph",  # pragma: allowlist secret
        passkey_locked_until=locked_until,
        passkey_failed_attempts=attempts,
    )
    return CurrentUser(
        user=user, scope=Scope(organization_id=oid, user_id=uid, role=UserRole(role))
    )


def _build(
    failure: PasskeyFailure | None = _ONE_FAILURE,
    reset: bool = True,
    now: datetime = T0,
) -> tuple[AdminSessionService, _FakeUsers, _FakeAudit, list[Any]]:
    order: list[Any] = []
    users = _FakeUsers(order, failure, reset)
    audit = _FakeAudit(order)
    service = AdminSessionService(
        users,  # type: ignore[arg-type]
        audit,  # type: ignore[arg-type]
        get_settings(),
        clock=_Clock(now),
    )
    return service, users, audit, order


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


@pytest.fixture
def token_spy(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    made: list[int] = []
    real = admin_session.create_admin_token

    def _spy(*a: Any, **k: Any) -> str:
        made.append(1)
        return real(*a, **k)

    monkeypatch.setattr(admin_session, "create_admin_token", _spy)
    return made


def _request(ip: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": URL,
            "headers": [],
            "query_string": b"",
            "client": (ip, 1),
        }
    )


def test_error_classes_contract() -> None:
    locked = AdminLockedError()
    assert locked.status_code == 423
    assert locked.code == "admin_locked"
    assert locked.message == LOCKED_MSG
    assert locked.commit_on_error is True
    limited = RateLimitedError()
    assert limited.status_code == 429
    assert limited.code == "rate_limited"
    assert limited.message == "Too many attempts, try again shortly."
    assert limited.commit_on_error is False
    rejected = PasskeyRejectedError("m")
    assert isinstance(rejected, InvalidCredentialsError)
    assert rejected.status_code == 401
    assert rejected.code == "invalid_credentials"
    assert rejected.commit_on_error is True
    assert InvalidCredentialsError.commit_on_error is False


def test_utc_now_is_aware_utc() -> None:
    now = utc_now()
    assert now.utcoffset() == timedelta(0)
    assert abs(now - datetime.now(UTC)) < timedelta(seconds=2)


async def test_ac_1_5_03_correct_passkey_during_lock_refused_without_verify(
    verify_spy: list[str], token_spy: list[int]
) -> None:
    current = _current(passkey_hash=hash_password(PASSKEY), locked_until=T0 + timedelta(minutes=1))
    service, users, audit, _ = _build()
    with pytest.raises(AdminLockedError) as exc:
        await service.unlock(current, SecretStr(PASSKEY))
    assert exc.value.status_code == 423
    assert exc.value.code == "admin_locked"
    assert exc.value.message == LOCKED_MSG
    assert exc.value.details == {}
    assert verify_spy == []
    assert token_spy == []
    assert users.calls == []
    assert len(audit.calls) == 1
    args, kwargs = audit.calls[0]
    assert args == (current.scope, AuditAction.ADMIN_UNLOCK_FAILED)
    assert kwargs["detail"] == {"reason": "locked"}


@pytest.mark.parametrize(
    ("locked_until", "locked"),
    [
        (T0 + timedelta(seconds=1), True),
        (T0, False),
        (T0 - timedelta(microseconds=1), False),
    ],
)
async def test_ac_1_5_03_lock_ends_at_locked_until(locked_until: datetime, locked: bool) -> None:
    current = _current(passkey_hash=hash_password(PASSKEY), locked_until=locked_until)
    service, users, audit, _ = _build()
    if locked:
        with pytest.raises(AdminLockedError):
            await service.unlock(current, SecretStr(PASSKEY))
        return
    out = await service.unlock(current, SecretStr(PASSKEY))
    assert isinstance(out, AdminTokenOut)
    assert len(users.calls) == 1
    name, args, kwargs = users.calls[0]
    assert name == "reset_passkey_failures"
    assert args == (current.scope,)
    assert kwargs == {"now": T0}
    assert len(audit.calls) == 1
    assert audit.calls[0][0][1] == AuditAction.ADMIN_UNLOCK


@pytest.mark.parametrize(("count", "left"), [(1, 4), (2, 3), (3, 2), (4, 1)])
async def test_fr_1_5_04_wrong_passkey_counts_and_reports_attempts_left(
    count: int, left: int, token_spy: list[int]
) -> None:
    current = _current(passkey_hash=hash_password(PASSKEY))
    service, users, audit, order = _build(failure=PasskeyFailure(count, None))
    with pytest.raises(PasskeyRejectedError) as exc:
        await service.unlock(current, SecretStr(PASSKEY2))
    assert exc.value.status_code == 401
    assert exc.value.code == "invalid_credentials"
    assert exc.value.message == f"Incorrect passkey ({left} attempts left)"
    assert exc.value.details == {"attempts_left": left}
    assert exc.value.commit_on_error is True
    assert len(users.calls) == 1
    name, args, kwargs = users.calls[0]
    assert name == "record_passkey_failure"
    assert args == (current.scope,)
    assert kwargs == {"now": T0, "max_attempts": 5, "lock_until": T0 + timedelta(minutes=15)}
    assert len(audit.calls) == 1
    a_args, a_kwargs = audit.calls[0]
    assert a_args == (current.scope, AuditAction.ADMIN_UNLOCK_FAILED)
    assert a_kwargs["detail"] == {"reason": "wrong_passkey"}
    assert order.index("record_passkey_failure") < order.index(
        ("audit", AuditAction.ADMIN_UNLOCK_FAILED)
    )
    assert token_spy == []


async def test_fr_1_5_04_fifth_failure_locks_with_423(token_spy: list[int]) -> None:
    current = _current(passkey_hash=hash_password(PASSKEY))
    service, _, audit, _ = _build(failure=PasskeyFailure(0, T0 + timedelta(minutes=15)))
    with pytest.raises(AdminLockedError) as exc:
        await service.unlock(current, SecretStr(PASSKEY2))
    assert exc.value.code == "admin_locked"
    assert exc.value.message == LOCKED_MSG
    assert exc.value.details == {}
    assert len(audit.calls) == 1
    assert audit.calls[0][1]["detail"] == {"reason": "wrong_passkey"}
    assert token_spy == []


async def test_failure_after_parallel_lock_returns_423(token_spy: list[int]) -> None:
    current = _current(passkey_hash=hash_password(PASSKEY))
    service, _, audit, _ = _build(failure=None)
    with pytest.raises(AdminLockedError):
        await service.unlock(current, SecretStr(PASSKEY2))
    assert len(audit.calls) == 1
    assert audit.calls[0][0][1] == AuditAction.ADMIN_UNLOCK_FAILED
    assert audit.calls[0][1]["detail"] == {"reason": "locked"}
    assert token_spy == []


async def test_fr_1_5_04_success_resets_counter_then_audits() -> None:
    current = _current(passkey_hash=hash_password(PASSKEY), attempts=3)
    service, users, _, order = _build()
    out = await service.unlock(current, SecretStr(PASSKEY))
    assert isinstance(out, AdminTokenOut)
    assert order == ["reset_passkey_failures", ("audit", AuditAction.ADMIN_UNLOCK)]
    assert users.calls[0][2] == {"now": T0}


async def test_success_after_parallel_lock_returns_423(token_spy: list[int]) -> None:
    current = _current(passkey_hash=hash_password(PASSKEY))
    service, _, audit, _ = _build(reset=False)
    with pytest.raises(AdminLockedError):
        await service.unlock(current, SecretStr(PASSKEY))
    assert len(audit.calls) == 1
    assert audit.calls[0][0][1] == AuditAction.ADMIN_UNLOCK_FAILED
    assert audit.calls[0][1]["detail"] == {"reason": "locked"}
    assert token_spy == []


async def test_lock_settings_come_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PASSKEY_MAX_ATTEMPTS", "3")
    monkeypatch.setenv("PASSKEY_LOCK_MIN", "2")
    get_settings.cache_clear()
    current = _current(passkey_hash=hash_password(PASSKEY))
    service, users, _, _ = _build(failure=PasskeyFailure(1, None))
    with pytest.raises(PasskeyRejectedError) as exc:
        await service.unlock(current, SecretStr(PASSKEY2))
    assert exc.value.message == "Incorrect passkey (2 attempts left)"
    assert users.calls[0][2] == {
        "now": T0,
        "max_attempts": 3,
        "lock_until": T0 + timedelta(minutes=2),
    }
    service, _, _, _ = _build(failure=PasskeyFailure(0, T0 + timedelta(minutes=2)))
    with pytest.raises(AdminLockedError) as locked:
        await service.unlock(current, SecretStr(PASSKEY2))
    assert locked.value.message == "Admin Mode is locked for 2 minutes."


async def test_role_and_missing_passkey_checked_before_lock(verify_spy: list[str]) -> None:
    locked_until = T0 + timedelta(minutes=5)
    service, users, audit, _ = _build()
    with pytest.raises(ForbiddenError):
        await service.unlock(
            _current("user", hash_password(PASSKEY), locked_until), SecretStr(PASSKEY)
        )
    with pytest.raises(ConflictError) as exc:
        await service.unlock(_current("admin", None, locked_until), SecretStr(PASSKEY))
    assert exc.value.status_code == 409
    assert users.calls == []
    assert audit.calls == []
    assert verify_spy == []


async def test_rate_limit_dependency_returns_rate_limited() -> None:
    assert UNLOCK_RATE_LIMIT == "10/minute"
    for _ in range(10):
        await limit_unlock_attempts(_request("10.9.9.1"))
    with pytest.raises(RateLimitedError) as exc:
        await limit_unlock_attempts(_request("10.9.9.1"))
    assert exc.value.status_code == 429
    assert exc.value.code == "rate_limited"
    assert exc.value.message == "Too many attempts, try again shortly."
    await limit_unlock_attempts(_request("10.9.9.2"))
    limiter.reset()
    await limit_unlock_attempts(_request("10.9.9.1"))
    limiter.reset()


@pytest.mark.parametrize(
    "bad",
    [
        None,
        SimpleNamespace(organization_id=uuid.uuid4(), user_id=uuid.uuid4(), role=UserRole.USER),
    ],
)
async def test_lockout_repository_methods_reject_non_scope(bad: Any) -> None:
    repo = UserRepository(_Untouchable())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Scope"):
        await repo.record_passkey_failure(bad, now=T0, max_attempts=5, lock_until=T0)
    with pytest.raises(TypeError, match="Scope"):
        await repo.reset_passkey_failures(bad, now=T0)


def test_unlock_route_wiring() -> None:
    routes = {getattr(r, "path", ""): r for r in admin_session_module.router.routes}
    unlock_deps = routes["/admin/unlock"].dependencies  # type: ignore[attr-defined]
    passkey_deps = routes["/admin/passkey"].dependencies  # type: ignore[attr-defined]
    assert any(d.dependency is limit_unlock_attempts for d in unlock_deps)
    assert not any(d.dependency is limit_unlock_attempts for d in passkey_deps)
    router_deps = admin_session_module.router.dependencies
    assert any(
        isinstance(d, DependsParam) and d.dependency is require_admin_role for d in router_deps
    )
