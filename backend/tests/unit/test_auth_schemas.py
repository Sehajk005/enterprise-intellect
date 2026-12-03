from collections.abc import AsyncIterator

import httpx
import pytest
from pydantic import BaseModel, ValidationError

from app.main import create_app
from app.schemas.auth import PASSWORD_MIN_LENGTH, NewPassword


class _SetPassword(BaseModel):
    password: NewPassword


@pytest.fixture
async def pclient() -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()

    @app.post("/api/v1/_t/set-password")
    async def _set(body: _SetPassword) -> dict[str, bool]:
        return {"ok": True}

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def test_password_min_length_constant_is_ten() -> None:
    assert PASSWORD_MIN_LENGTH == 10


def test_nine_character_password_is_rejected() -> None:
    with pytest.raises(ValidationError) as ei:
        _SetPassword(password="short-pw9")  # pragma: allowlist secret
    errors = ei.value.errors()
    assert len(errors) == 1
    assert errors[0]["loc"] == ("password",)
    assert errors[0]["type"] == "too_short"


def test_ten_character_password_is_accepted() -> None:
    m = _SetPassword(password="0123456789")  # pragma: allowlist secret
    assert m.password.get_secret_value() == "0123456789"  # pragma: allowlist secret


def test_password_is_secret_in_repr_and_dump() -> None:
    pw = "a-long-enough-password"  # pragma: allowlist secret
    m = _SetPassword(password=pw)
    assert pw not in repr(m)
    assert pw not in str(m)
    assert pw not in m.model_dump_json()


def test_whitespace_counts_and_is_not_stripped() -> None:
    m = _SetPassword(password="  12345678")  # pragma: allowlist secret
    assert m.password.get_secret_value() == "  12345678"  # pragma: allowlist secret
    with pytest.raises(ValidationError):
        _SetPassword(password=" 1234567 ")  # pragma: allowlist secret


def test_unicode_length_counts_characters() -> None:
    with pytest.raises(ValidationError):
        _SetPassword(password="é" * 9)  # pragma: allowlist secret
    assert _SetPassword(password="é" * 10).password.get_secret_value() == "é" * 10


async def test_short_password_returns_422_validation_error_without_echo(
    pclient: httpx.AsyncClient,
) -> None:
    # pragma: allowlist nextline secret
    r = await pclient.post("/api/v1/_t/set-password", json={"password": "short-pw9"})
    assert r.status_code == 422
    body = r.json()
    assert body["error"]["code"] == "validation_error"
    assert body["error"]["details"]["fields"][0]["field"] == "body.password"
    assert "short-pw9" not in r.text
    assert r.headers["X-Request-ID"]


@pytest.mark.parametrize("payload", [{}, {"password": 1234567890}])
async def test_missing_or_non_string_password_returns_422(
    pclient: httpx.AsyncClient, payload: dict[str, int]
) -> None:
    r = await pclient.post("/api/v1/_t/set-password", json=payload)
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_error"
    assert "body.password" in [f["field"] for f in err["details"]["fields"]]
