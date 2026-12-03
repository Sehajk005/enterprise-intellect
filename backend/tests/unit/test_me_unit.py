"""Unit tests for 1.4.6 `/auth/me` pieces (no database)."""

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import get_settings
from app.core.errors import UnauthorizedError
from app.core.scope import Scope
from app.models import User
from app.models.enums import UserRole
from app.repositories.users import UserRepository
from app.schemas.auth import MeOut
from app.services.auth import AuthService, CurrentUser

ME_KEYS = {
    "id",
    "email",
    "role",
    "organization_id",
    "organization_name",
    "passkey_set",
    "must_change_password",
}


class _Untouchable:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError("session must not be touched")


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        async def _call(*a: Any, **k: Any) -> Any:
            self.calls.append(name)

        return _call


class _FakeUsers:
    def __init__(self, name: str | None) -> None:
        self.name = name
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def get_organization_name(self, *a: Any, **k: Any) -> str | None:
        self.calls.append((a, k))
        return self.name

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected call {name}")


def _service(users: Any, tokens: Any | None = None) -> AuthService:
    return AuthService(users, tokens or _Recorder(), get_settings())  # type: ignore[arg-type]


def _user(
    role: str = "admin", passkey: str | None = "h", must_change: bool = False
) -> tuple[User, Scope]:
    uid, oid = uuid.uuid4(), uuid.uuid4()
    user = User(
        id=uid,
        organization_id=oid,
        email="a@x.test",
        role=role,
        admin_passkey_hash=passkey,
        must_change_password=must_change,
        password_hash="ph",  # pragma: allowlist secret
    )
    return user, Scope(organization_id=oid, user_id=uid, role=UserRole(role))


def test_ac_1_4_06_meout_has_exact_fields_and_no_hash() -> None:
    assert set(MeOut.model_fields) == ME_KEYS
    assert not any("hash" in name for name in MeOut.model_fields)
    u, o = uuid.uuid4(), uuid.uuid4()
    base: dict[str, Any] = {
        "id": u,
        "email": "a@x.test",
        "organization_id": o,
        "organization_name": "Acme",
        "passkey_set": False,
        "must_change_password": False,
    }
    with pytest.raises(ValidationError):
        MeOut(role="owner", **base)  # type: ignore[arg-type]
    dumped = MeOut(role="user", **base).model_dump(mode="json")
    assert set(dumped) == ME_KEYS
    assert dumped["id"] == str(u)
    assert dumped["organization_id"] == str(o)


async def test_me_builds_meout_from_current_user() -> None:
    user, scope = _user("admin", "h", True)
    users, tokens = _FakeUsers("Acme"), _Recorder()
    result = await _service(users, tokens).me(CurrentUser(user=user, scope=scope))
    assert result == MeOut(
        id=user.id,
        email="a@x.test",
        role="admin",
        organization_id=user.organization_id,
        organization_name="Acme",
        passkey_set=True,
        must_change_password=True,
    )
    assert users.calls == [((scope,), {})]
    assert tokens.calls == []
    dumped = result.model_dump_json()
    assert '"ph"' not in dumped and '"h"' not in dumped


@pytest.mark.parametrize(
    ("role", "passkey", "expected"),
    [("admin", "h", True), ("admin", None, False), ("user", "h", False), ("user", None, False)],
)
async def test_me_passkey_set_only_for_admin_with_hash(
    role: str, passkey: str | None, expected: bool
) -> None:
    user, scope = _user(role, passkey)
    result = await _service(_FakeUsers("Acme")).me(CurrentUser(user=user, scope=scope))
    assert result.passkey_set is expected
    assert result.role == scope.role.value


async def test_me_missing_organization_raises_unauthorized() -> None:
    user, scope = _user()
    with pytest.raises(UnauthorizedError):
        await _service(_FakeUsers(None)).me(CurrentUser(user=user, scope=scope))


@pytest.mark.parametrize(
    "bad",
    [
        None,
        SimpleNamespace(organization_id=uuid.uuid4(), user_id=uuid.uuid4(), role=UserRole.USER),
    ],
)
async def test_get_organization_name_rejects_non_scope(bad: Any) -> None:
    repo = UserRepository(_Untouchable())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Scope"):
        await repo.get_organization_name(bad)
