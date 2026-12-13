"""Unit tests for 1.4.4 refresh pieces (no database)."""

import inspect
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Self

import pytest
from starlette.requests import Request

from app.core import errors
from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import (
    AppError,
    RefreshTokenReusedError,
    SessionEndedError,
    UnauthorizedError,
)
from app.repositories.refresh_tokens import RefreshTokenRepository
from app.services.auth import AuthService

MESSAGE = "Your session has ended. Please log in again."


class FakeSession:
    def __init__(self, commit_error: Exception | None = None) -> None:
        self.commits = 0
        self.rollbacks = 0
        self.closes = 0
        self.commit_error = commit_error

    async def commit(self) -> None:
        self.commits += 1
        if self.commit_error is not None:
            raise self.commit_error

    async def rollback(self) -> None:
        self.rollbacks += 1

    async def close(self) -> None:
        self.closes += 1

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


def fake_request(session: FakeSession) -> Request:
    state = SimpleNamespace(db_sessionmaker=lambda: session)
    return Request({"type": "http", "app": SimpleNamespace(state=state), "headers": []})


def test_session_ended_error_shape() -> None:
    err = SessionEndedError()
    assert err.status_code == 401
    assert err.code == "unauthorized"
    assert err.message == MESSAGE
    assert err.details == {}
    assert isinstance(err, UnauthorizedError)
    assert err.commit_on_error is False


_COMMITTING = {
    "RefreshTokenReusedError",
    "PasskeyRejectedError",
    "AdminLockedError",
    "GenerationFailedError",
}


def test_only_reused_error_commits_on_error() -> None:
    err = RefreshTokenReusedError()
    assert isinstance(err, SessionEndedError)
    assert (err.status_code, err.code, err.message) == (401, "unauthorized", MESSAGE)
    assert err.commit_on_error is True
    assert AppError.commit_on_error is False
    for name, cls in inspect.getmembers(errors, inspect.isclass):
        # 1.5.3 adds two more: the passkey failure count and the lock must persist with the error.
        if issubclass(cls, AppError) and cls.__name__ not in _COMMITTING:
            assert cls.commit_on_error is False, name


async def test_get_db_commits_then_reraises_for_commit_on_error() -> None:
    s = FakeSession()
    gen: Any = get_db(fake_request(s))
    await anext(gen)
    err = RefreshTokenReusedError()
    with pytest.raises(RefreshTokenReusedError) as info:
        await gen.athrow(err)
    assert info.value is err
    assert (s.commits, s.rollbacks, s.closes) == (1, 0, 1)


async def test_get_db_rolls_back_for_session_ended_error() -> None:
    s = FakeSession()
    gen: Any = get_db(fake_request(s))
    await anext(gen)
    err = SessionEndedError()
    with pytest.raises(SessionEndedError) as info:
        await gen.athrow(err)
    assert info.value is err
    assert (s.commits, s.rollbacks, s.closes) == (0, 1, 1)


async def test_get_db_commit_on_error_commit_failure_propagates() -> None:
    s = FakeSession(commit_error=RuntimeError("commit"))
    gen: Any = get_db(fake_request(s))
    await anext(gen)
    with pytest.raises(RuntimeError):
        await gen.athrow(RefreshTokenReusedError())
    assert (s.commits, s.rollbacks, s.closes) == (1, 1, 1)


class _Untouchable:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError("session must not be touched")


@pytest.mark.parametrize("method", ["mark_rotated", "revoke_chain"])
@pytest.mark.parametrize(
    "bad", [None, SimpleNamespace(organization_id=uuid.uuid4(), user_id=uuid.uuid4())]
)
async def test_scoped_refresh_methods_reject_non_scope(method: str, bad: Any) -> None:
    repo = RefreshTokenRepository(_Untouchable())  # type: ignore[arg-type]
    now = datetime.now(UTC)
    with pytest.raises(TypeError, match="Scope"):
        if method == "mark_rotated":
            await repo.mark_rotated(bad, uuid.uuid4(), replaced_by=uuid.uuid4(), at=now)
        else:
            await repo.revoke_chain(bad, uuid.uuid4(), at=now)


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        async def _call(*a: Any, **k: Any) -> Any:
            self.calls.append(name)

        return _call


@pytest.mark.parametrize("value", [None, ""])
async def test_refresh_without_cookie_raises_before_any_repo_call(value: str | None) -> None:
    users, tokens = _Recorder(), _Recorder()
    service = AuthService(users, tokens, get_settings())  # type: ignore[arg-type]
    with pytest.raises(SessionEndedError) as info:
        await service.refresh(value)
    assert not isinstance(info.value, RefreshTokenReusedError)
    assert users.calls == [] and tokens.calls == []
