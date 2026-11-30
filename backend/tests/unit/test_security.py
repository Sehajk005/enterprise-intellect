"""Password hashing (argon2id)."""

from app.core.security import hash_password, verify_password

PW = "correct horse battery"  # pragma: allowlist secret


def test_hash_password_is_argon2id_and_not_the_password() -> None:
    hashed = hash_password(PW)
    assert hashed.startswith("$argon2id$")
    assert hashed != PW


def test_verify_password_right_and_wrong() -> None:
    hashed = hash_password(PW)
    assert verify_password(hashed, PW) is True
    assert verify_password(hashed, PW + "x") is False


def test_verify_password_malformed_hash_returns_false() -> None:
    assert verify_password("not-a-hash", PW) is False
    assert verify_password("", PW) is False


def test_hash_password_is_salted() -> None:
    first = hash_password(PW)
    second = hash_password(PW)
    assert first != second
    assert verify_password(first, PW)
    assert verify_password(second, PW)
