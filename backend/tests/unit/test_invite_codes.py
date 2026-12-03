"""Invite code generation, normalisation, hashing and schemas for 1.6.1 (no database)."""

import hashlib
import re
import uuid

import pytest
from pydantic import ValidationError

from app.core import security
from app.core.security import (
    INVITE_CODE_ALPHABET,
    generate_invite_code,
    hash_invite_code,
    normalize_invite_code,
)
from app.schemas.admin import InviteIn, InviteOut

CODE_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{4}(-[0-9A-HJKMNP-TV-Z]{4}){5}-[0-9A-HJKMNP-TV-Z]{2}$")


def test_nfr_1_6_01_generated_code_format() -> None:
    for _ in range(1000):
        code = generate_invite_code()
        assert CODE_RE.match(code)
        assert len(code) == 32
        assert len(code.replace("-", "")) == 26
        assert not set(code) & set("ILOUabcdefghijklmnopqrstuvwxyz")  # pragma: allowlist secret


def test_nfr_1_6_01_code_uses_secrets_and_is_unique(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(security.secrets, "choice", lambda seq: "Z")
        assert generate_invite_code() == "ZZZZ-ZZZZ-ZZZZ-ZZZZ-ZZZZ-ZZZZ-ZZ"
    assert len({generate_invite_code() for _ in range(1000)}) == 1000
    assert len(set(INVITE_CODE_ALPHABET)) == 32


def test_edge_normalize_invite_code() -> None:
    expected = "K7Q2M9XDAB12CD34EF56GH789Z"
    for raw in (
        " k7q2-m9xd-ab12-cd34-ef56-gh78-9z ",
        "K7Q2 M9XD AB12 CD34 EF56 GH78 9Z",
        "k7q2m9xdab12cd34ef56gh789z",
        "\tK7Q2-M9XD-AB12-CD34-EF56-GH78-9Z\n",
    ):
        assert normalize_invite_code(raw) == expected


def test_hash_invite_code_is_sha256_of_normalized_form() -> None:
    c = generate_invite_code()
    norm = normalize_invite_code(c)
    want = hashlib.sha256(norm.encode()).hexdigest()
    spaced = " ".join(c.split("-"))
    for variant in (c, c.lower(), c.replace("-", ""), spaced):
        assert hash_invite_code(variant) == want
    assert re.fullmatch(r"[0-9a-f]{64}", want)
    assert want != c
    assert c not in want
    assert norm not in want
    assert hash_invite_code(generate_invite_code()) != want


def test_edge_invite_in_expiry_bounds() -> None:
    assert InviteIn.model_validate({}).expires_in_days is None
    assert InviteIn.model_validate({"expires_in_days": None}).expires_in_days is None
    for ok in (1, 30, 7):
        assert InviteIn.model_validate({"expires_in_days": ok}).expires_in_days == ok
    for bad in (0, 31, -1, 7.5, "abc", True, "7", 7.0):
        with pytest.raises(ValidationError) as exc:
            InviteIn.model_validate({"expires_in_days": bad})
        assert exc.value.errors()[0]["loc"] == ("expires_in_days",)
    extra = InviteIn.model_validate(
        {"expires_in_days": 5, "role": "admin", "organization_id": str(uuid.uuid4())}
    )
    assert extra.model_dump() == {"expires_in_days": 5}
    assert set(InviteOut.model_fields) == {"code", "expires_at"}
