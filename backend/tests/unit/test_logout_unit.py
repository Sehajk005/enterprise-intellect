"""Unit tests for 1.4.5 logout pieces (no database)."""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.config import get_settings
from app.core.scope import Scope
from app.models.enums import UserRole
from app.repositories.refresh_tokens import RefreshTokenRepository
from app.services.auth import AuthService


def _scope() -> Scope:
    return Scope(organization_id=uuid.uuid4(), user_id=uuid.uuid4(), role=UserRole.USER)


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


class _FakeTokens:
    def __init__(self, found: uuid.UUID | None) -> None:
        self.found = found
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    async def get_id_by_hash(self, *a: Any, **k: Any) -> uuid.UUID | None:
        self.calls.append(("get_id_by_hash", a, k))
        return self.found

    async def revoke_chain(self, *a: Any, **k: Any) -> int:
        self.calls.append(("revoke_chain", a, k))
        return 1

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected call {name}")


@pytest.mark.parametrize("value", [None, ""])
async def test_logout_without_cookie_makes_no_repo_call(value: str | None) -> None:
    users, tokens = _Recorder(), _Recorder()
    service = AuthService(users, tokens, get_settings())  # type: ignore[arg-type]
    await service.logout(_scope(), value)
    assert users.calls == [] and tokens.calls == []


@pytest.mark.parametrize(
    "bad", [None, SimpleNamespace(organization_id=uuid.uuid4(), user_id=uuid.uuid4())]
)
async def test_get_id_by_hash_rejects_non_scope(bad: Any) -> None:
    repo = RefreshTokenRepository(_Untouchable())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Scope"):
        await repo.get_id_by_hash(bad, "abc")


@pytest.mark.parametrize("found", [uuid.uuid4(), None])
async def test_logout_hashes_cookie_and_revokes_found_token(found: uuid.UUID | None) -> None:
    users, tokens = _Recorder(), _FakeTokens(found)
    service = AuthService(users, tokens, get_settings())  # type: ignore[arg-type]
    scope = _scope()
    await service.logout(scope, "raw")
    digest = hashlib.sha256(b"raw").hexdigest()
    assert tokens.calls[0] == ("get_id_by_hash", (scope, digest), {})
    if found is None:
        assert len(tokens.calls) == 1
    else:
        assert len(tokens.calls) == 2
        name, args, kwargs = tokens.calls[1]
        assert name == "revoke_chain"
        assert args == (scope, found)
        at = kwargs["at"]
        assert at.tzinfo is not None and at.utcoffset() == timedelta(0)
        assert abs(datetime.now(UTC) - at) < timedelta(seconds=5)
        assert set(kwargs) == {"at"}
    assert users.calls == []
