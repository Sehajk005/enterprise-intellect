"""Unit tests for 1.4.3 login pieces (no database)."""

import base64
import hashlib
import re
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.core.errors import InvalidCredentialsError, UnauthorizedError
from app.core.security import (
    REFRESH_TOKEN_BYTES,
    dummy_password_hash,
    generate_refresh_token,
    hash_refresh_token,
    verify_password,
)
from app.schemas.auth import LoginIn, TokenOut
from app.services.auth import LoginResult


def test_refresh_token_is_random_256_bit() -> None:
    a, b = generate_refresh_token(), generate_refresh_token()
    assert REFRESH_TOKEN_BYTES == 32
    assert len(base64.urlsafe_b64decode(a + "=")) == 32
    assert len(base64.urlsafe_b64decode(b + "=")) == 32
    assert a != b


def test_refresh_token_hash_is_sha256_hex() -> None:
    t = generate_refresh_token()
    h = hash_refresh_token(t)
    assert h == hashlib.sha256(t.encode()).hexdigest()
    assert len(h) == 64
    assert re.fullmatch(r"[0-9a-f]{64}", h)
    assert h != t
    assert hash_refresh_token(t) == h


def test_dummy_password_hash_is_argon2id_and_cached() -> None:
    h = dummy_password_hash()
    assert h.startswith("$argon2id$")
    assert dummy_password_hash() == h
    assert verify_password(h, "anything") is False


def test_login_in_password_has_no_minimum() -> None:
    body = LoginIn.model_validate({"email": "a@b.c", "password": "x"})
    assert body.password.get_secret_value() == "x"
    secret = "hunter2-unique-marker"  # pragma: allowlist secret
    body = LoginIn.model_validate({"email": "a@b.c", "password": secret})
    assert secret not in repr(body)
    assert secret not in body.model_dump_json()


def test_login_in_normalises_email() -> None:
    body = LoginIn.model_validate({"email": "  User@Example.TEST ", "password": "pw"})
    assert body.email == "user@example.test"


@pytest.mark.parametrize(
    "data",
    [
        {"email": "", "password": "pw"},  # pragma: allowlist secret
        {"email": "   ", "password": "pw"},  # pragma: allowlist secret
        {"email": "a" * 321, "password": "pw"},  # pragma: allowlist secret
        {"password": "pw"},  # pragma: allowlist secret
        {"email": "a@b.c"},
        {"email": "a@b.c", "password": 123},
    ],
)
def test_login_in_rejects_bad_input(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        LoginIn.model_validate(data)


def test_token_out_has_only_access_token_and_expires_in() -> None:
    assert set(TokenOut.model_fields) == {"access_token", "expires_in"}


def test_invalid_credentials_error_shape() -> None:
    err = InvalidCredentialsError()
    assert err.status_code == 401
    assert err.code == "invalid_credentials"
    assert err.message == "Email or password is incorrect"
    assert err.details == {}
    assert isinstance(err, UnauthorizedError)


def test_login_result_repr_hides_refresh_token() -> None:
    raw = "raw-refresh-token-marker"  # pragma: allowlist secret
    res = LoginResult(
        access_token="acc",
        expires_in=900,
        refresh_token=raw,
        refresh_expires_at=datetime.now(UTC),
    )
    assert raw not in repr(res)


def test_login_in_rejects_nul_email_without_echo() -> None:
    with pytest.raises(ValidationError) as ei:
        LoginIn.model_validate({"email": "a\x00b@example.test", "password": "x"})
    assert "a\x00b" not in str(ei.value)


def test_verify_password_unencodable_is_false() -> None:
    assert verify_password(dummy_password_hash(), "\ud800") is False
