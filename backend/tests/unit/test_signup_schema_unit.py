"""Signup schema, code-format and error-class tests for 1.6.2."""

import pytest
from pydantic import SecretStr, ValidationError

from app.core.errors import EmailTakenError, InviteInvalidError
from app.core.security import generate_invite_code, is_well_formed_invite_code
from app.schemas.auth import SignupIn, SignupOut

PW = "correct-horse-battery"  # pragma: allowlist secret
ALPHA = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _body(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "invite_code": generate_invite_code(),
        "email": "a@example.test",
        "password": PW,
        "password_confirm": PW,
    }
    base.update(over)
    return base


def test_nfr_1_6_01_is_well_formed_invite_code() -> None:
    c = generate_invite_code()
    for good in (c, c.lower(), c.replace("-", ""), c.replace("-", " "), f"\t{c}\n"):
        assert is_well_formed_invite_code(good) is True
    valid26 = "A" * 26
    for bad in (
        "",
        "ABC",
        "A" * 25,
        "A" * 27,
        "I" + "A" * 25,
        "L" + "A" * 25,
        "O" + "A" * 25,
        "U" + "A" * 25,
        "\ud800" * 26,
        "０" * 26,
        "A" * 10000,
    ):
        assert is_well_formed_invite_code(bad) is False
    assert is_well_formed_invite_code(valid26) is True


def test_signup_in_valid_body_and_email_normalised() -> None:
    code = generate_invite_code()
    m = SignupIn.model_validate(_body(invite_code=code, email="  Alice@Example.TEST "))
    assert m.email == "alice@example.test"
    assert m.invite_code == code
    assert isinstance(m.password, SecretStr)
    assert isinstance(m.password_confirm, SecretStr)
    assert PW not in repr(m)


def test_ac_1_6_04_fr_1_6_04_signup_in_ignores_role_and_org() -> None:
    m = SignupIn.model_validate(
        _body(
            role="admin",
            organization_id="00000000-0000-0000-0000-000000000001",
            must_change_password=True,
            id="00000000-0000-0000-0000-000000000002",
        )
    )
    assert set(SignupIn.model_fields) == {"invite_code", "email", "password", "password_confirm"}
    dumped = m.model_dump()
    for key in ("role", "organization_id", "must_change_password", "id"):
        assert key not in dumped
    assert set(SignupOut.model_fields) == {"id", "email", "role"}
    with pytest.raises(ValidationError):
        SignupOut.model_validate(
            {"id": "00000000-0000-0000-0000-000000000002", "email": "a@b.c", "role": "admin"}
        )


def test_err_password_under_10_or_mismatch_422_fields() -> None:
    with pytest.raises(ValidationError) as a:
        SignupIn.model_validate(_body(password="a" * 9, password_confirm="a" * 9))
    assert [e["loc"] for e in a.value.errors()] == [("password",)]

    with pytest.raises(ValidationError) as b:
        SignupIn.model_validate(_body(password="a" * 10, password_confirm="b" * 10))
    errs = b.value.errors()
    assert len(errs) == 1
    assert errs[0]["loc"] == ("password_confirm",)
    assert errs[0]["type"] == "password_mismatch"
    assert errs[0]["msg"] == "Passwords do not match"

    with pytest.raises(ValidationError) as c:
        SignupIn.model_validate(_body(password="a" * 9, password_confirm="b" * 9))
    assert [e["loc"] for e in c.value.errors()] == [("password",)]

    SignupIn.model_validate(_body(password="a" * 10, password_confirm="a" * 10))


def test_signup_in_rejects_bad_email_and_unencodable_password() -> None:
    for email in ("", "no-at", "@x.test", "a@", "a@b@c.test", "a b@c.test", "a\x00@b.test"):
        with pytest.raises(ValidationError) as e:
            SignupIn.model_validate(_body(email=email))
        assert {x["loc"] for x in e.value.errors()} == {("email",)}
    with pytest.raises(ValidationError) as e2:
        SignupIn.model_validate(_body(email="a" * 310 + "@example.test"))
    assert {x["loc"] for x in e2.value.errors()} == {("email",)}
    with pytest.raises(ValidationError) as e3:
        SignupIn.model_validate(_body(password="\ud800" * 10, password_confirm="\ud800" * 10))
    assert ("password",) in {x["loc"] for x in e3.value.errors()}
    missing = _body()
    del missing["invite_code"]
    with pytest.raises(ValidationError) as e4:
        SignupIn.model_validate(missing)
    assert {x["loc"] for x in e4.value.errors()} == {("invite_code",)}
    with pytest.raises(ValidationError) as e5:
        SignupIn.model_validate(_body(invite_code=123))
    assert {x["loc"] for x in e5.value.errors()} == {("invite_code",)}


def test_err_invite_invalid_and_email_taken_error_classes() -> None:
    a = InviteInvalidError()
    assert (a.status_code, a.code, a.message) == (
        400,
        "invite_invalid",
        "This invite code is invalid or has expired",
    )
    b = EmailTakenError()
    assert (b.status_code, b.code, b.message) == (
        409,
        "email_taken",
        "An account with this email already exists",
    )
    assert a.commit_on_error is False
    assert b.commit_on_error is False
