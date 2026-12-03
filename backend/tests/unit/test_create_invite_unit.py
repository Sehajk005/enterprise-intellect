"""AdminService.create_invite for 1.6.1 with fakes (no database)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.core.config import Settings, get_settings
from app.core.errors import ForbiddenError
from app.core.logging import request_id_var
from app.core.scope import Scope
from app.core.security import hash_invite_code
from app.models import User
from app.models.enums import AuditAction, UserRole
from app.schemas.admin import InviteOut
from app.services.admin import AdminService
from app.services.auth import CurrentUser

T = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
DAY = timedelta(days=1)


class _Untouchable:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError("must not be touched")


class _FakeInvites:
    def __init__(self, log: list[str]) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.invite_id = uuid.uuid4()
        self._log = log

    async def create(self, *a: Any, **k: Any) -> Any:
        self._log.append("create")
        self.calls.append((a, k))
        return type("Inv", (), {"id": self.invite_id})()


class _FakeAudit:
    def __init__(self, log: list[str], exc: Exception | None = None) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.exc = exc
        self._log = log

    async def record(self, *a: Any, **k: Any) -> object:
        self._log.append("audit")
        self.calls.append((a, k))
        if self.exc:
            raise self.exc
        return object()


def _current(role: str = "admin") -> CurrentUser:
    uid, oid = uuid.uuid4(), uuid.uuid4()
    user = User(
        id=uid,
        organization_id=oid,
        email="a@x.test",
        role=role,
        password_hash="ph",  # pragma: allowlist secret
    )
    return CurrentUser(
        user=user, scope=Scope(organization_id=oid, user_id=uid, role=UserRole(role))
    )


def _svc(invites: Any, audit: Any, settings: Settings | None = None) -> AdminService:
    return AdminService(invites, audit, settings or get_settings(), clock=lambda: T)


@pytest.fixture(autouse=True)
def _clear_settings() -> Any:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def test_fr_1_6_01_service_stores_only_hash_and_returns_code() -> None:
    log: list[str] = []
    invites, current = _FakeInvites(log), _current()
    result = await _svc(invites, _FakeAudit(log)).create_invite(current, None)
    assert isinstance(result, InviteOut)
    assert len(invites.calls) == 1
    args, kwargs = invites.calls[0]
    assert args[0] is current.scope
    assert kwargs["code_hash"] == hash_invite_code(result.code)
    assert kwargs["code_hash"] != result.code
    assert kwargs["expires_at"] == T + 7 * DAY
    assert result.expires_at == T + 7 * DAY


async def test_ac_1_6_01_service_expiry_default_and_range(monkeypatch: pytest.MonkeyPatch) -> None:
    for days in (1, 30):
        out = await _svc(_FakeInvites([]), _FakeAudit([])).create_invite(_current(), days)
        assert out.expires_at == T + days * DAY
    monkeypatch.setenv("INVITE_TTL_DAYS", "3")
    get_settings.cache_clear()
    out = await _svc(_FakeInvites([]), _FakeAudit([]), get_settings()).create_invite(
        _current(), None
    )
    assert out.expires_at == T + 3 * DAY


async def test_fr_1_6_02_service_audits_invite_create() -> None:
    log: list[str] = []
    invites, audit, current = _FakeInvites(log), _FakeAudit(log), _current()
    token = request_id_var.set("rid-1")
    try:
        out = await _svc(invites, audit).create_invite(current, 7)
    finally:
        request_id_var.reset(token)
    assert log == ["create", "audit"]
    assert len(audit.calls) == 1
    args, kwargs = audit.calls[0]
    assert args == (current.scope, AuditAction.INVITE_CREATE)
    assert kwargs["detail"] == {
        "invite_id": str(invites.invite_id),
        "invite_expires_at": (T + 7 * DAY).isoformat(),
    }
    assert kwargs["request_id"] == "rid-1"
    text = str(kwargs["detail"])
    assert out.code not in text
    assert out.code.replace("-", "") not in text
    assert hash_invite_code(out.code) not in text


async def test_service_refuses_non_admin_role() -> None:
    with pytest.raises(ForbiddenError) as exc:
        await _svc(_Untouchable(), _Untouchable()).create_invite(_current("user"), 7)
    assert exc.value.status_code == 403
    assert exc.value.code == "forbidden"


async def test_service_audit_failure_propagates() -> None:
    log: list[str] = []
    with pytest.raises(RuntimeError):
        await _svc(_FakeInvites(log), _FakeAudit(log, RuntimeError("db"))).create_invite(
            _current(), 7
        )
