"""Unit tests for 1.5.1 set-passkey pieces (no database)."""

import inspect
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import get_settings
from app.core.deps import require_admin_role
from app.core.errors import ConflictError, ForbiddenError
from app.core.scope import Scope
from app.core.security import verify_password
from app.models import User
from app.models.enums import UserRole
from app.repositories.users import UserRepository
from app.schemas.auth import PASSKEY_MIN_LENGTH, PasskeyIn
from app.services import admin_session
from app.services.admin_session import AdminSessionService
from app.services.auth import CurrentUser

PASSKEY = "first-admin-passkey"  # pragma: allowlist secret
ALREADY_SET = "An admin passkey is already set."


class _Untouchable:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError("session must not be touched")


class _FakeUsers:
    def __init__(self, result: bool = True) -> None:
        self.result = result
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def set_admin_passkey_hash(self, *a: Any, **k: Any) -> bool:
        self.calls.append((a, k))
        return self.result

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected call {name}")


def _current(role: str = "admin", passkey: str | None = None) -> CurrentUser:
    uid, oid = uuid.uuid4(), uuid.uuid4()
    user = User(
        id=uid,
        organization_id=oid,
        email="a@x.test",
        role=role,
        admin_passkey_hash=passkey,
        password_hash="ph",  # pragma: allowlist secret
    )
    return CurrentUser(
        user=user, scope=Scope(organization_id=oid, user_id=uid, role=UserRole(role))
    )


def _spy(calls: list[str]) -> Any:
    def _hash(password: str) -> str:
        calls.append(password)
        return "x"

    return _hash


def _service(users: Any) -> AdminSessionService:
    return AdminSessionService(users, _Untouchable(), get_settings())  # type: ignore[arg-type]


def test_nfr_1_5_01_passkey_in_min_length_and_secret() -> None:
    assert PASSKEY_MIN_LENGTH == 8
    with pytest.raises(ValidationError):
        PasskeyIn(passkey="a" * 7)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        PasskeyIn()  # type: ignore[call-arg]
    model = PasskeyIn(passkey="a1b2c3d4-secret")  # type: ignore[arg-type]
    for text in (repr(model), str(model), model.model_dump_json()):
        assert "a1b2c3d4-secret" not in text
    assert PasskeyIn(passkey="a" * 8)  # type: ignore[arg-type]


def test_wr_01_passkey_in_rejects_lone_surrogate() -> None:
    with pytest.raises(ValidationError) as exc:
        PasskeyIn.model_validate({"passkey": "abcdefgh\ud800"})
    assert [e["msg"] for e in exc.value.errors()] == ["Value error, must be valid text"]


async def test_fr_1_5_01_set_passkey_stores_argon2id_hash() -> None:
    current, users = _current(), _FakeUsers(True)
    await _service(users).set_passkey(current, SecretStr(PASSKEY))
    assert len(users.calls) == 1
    args, _ = users.calls[0]
    assert args[0] is current.scope
    stored = args[1]
    assert stored.startswith("$argon2id$")
    assert stored != PASSKEY
    assert verify_password(stored, PASSKEY) is True


async def test_ac_1_5_01_already_set_raises_conflict_without_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy: list[str] = []
    monkeypatch.setattr(admin_session, "hash_password", _spy(spy))
    users = _FakeUsers(True)
    with pytest.raises(ConflictError) as exc:
        await _service(users).set_passkey(
            _current(passkey="$argon2id$existing"), SecretStr(PASSKEY)
        )
    assert exc.value.code == "conflict"
    assert exc.value.status_code == 409
    assert exc.value.message == ALREADY_SET
    assert users.calls == []
    assert spy == []


async def test_set_passkey_lost_race_raises_conflict() -> None:
    with pytest.raises(ConflictError) as exc:
        await _service(_FakeUsers(False)).set_passkey(_current(), SecretStr(PASSKEY))
    assert exc.value.message == ALREADY_SET


async def test_ac_1_5_01_service_refuses_user_role(monkeypatch: pytest.MonkeyPatch) -> None:
    spy: list[str] = []
    monkeypatch.setattr(admin_session, "hash_password", _spy(spy))
    users = _FakeUsers(True)
    with pytest.raises(ForbiddenError) as exc:
        await _service(users).set_passkey(_current("user"), SecretStr(PASSKEY))
    assert exc.value.code == "forbidden"
    assert exc.value.status_code == 403
    assert users.calls == []
    assert spy == []


async def test_require_admin_role() -> None:
    admin = _current("admin")
    assert await require_admin_role(admin) is admin
    with pytest.raises(ForbiddenError) as exc:
        await require_admin_role(_current("user"))
    assert exc.value.code == "forbidden"
    assert exc.value.message == "You don't have permission to do that."


@pytest.mark.parametrize(
    "bad",
    [
        None,
        SimpleNamespace(organization_id=uuid.uuid4(), user_id=uuid.uuid4(), role=UserRole.USER),
    ],
)
async def test_set_admin_passkey_hash_rejects_non_scope(bad: Any) -> None:
    repo = UserRepository(_Untouchable())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Scope"):
        await repo.set_admin_passkey_hash(bad, "h")


def test_admin_session_service_has_no_db_imports() -> None:
    source = inspect.getsource(admin_session)
    for banned in ("sqlalchemy", "app.core.db", "pinecone"):
        assert banned not in source
