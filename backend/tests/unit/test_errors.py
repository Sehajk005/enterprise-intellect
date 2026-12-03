import re

import pytest
from pydantic import ValidationError
from starlette.requests import Request

from app.core.errors import (
    GENERIC_500_MESSAGE,
    AppError,
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
    UnprocessableError,
    UpstreamUnavailableError,
    resolve_request_id,
)
from app.core.logging import request_id_var
from app.schemas.common import ErrorBody


def _request(state: dict[str, str]) -> Request:
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [], "state": state})


def test_app_error_defaults() -> None:
    e = AppError()
    assert e.status_code == 500
    assert e.code == "internal_error"
    assert e.message == GENERIC_500_MESSAGE
    assert e.details == {}
    assert str(e) == e.message


def test_not_found_error_defaults() -> None:
    e = NotFoundError()
    assert isinstance(e, AppError)
    assert e.status_code == 404
    assert e.code == "not_found"
    assert e.message == "This item doesn't exist or you don't have access."


@pytest.mark.parametrize(
    ("cls", "status", "code"),
    [
        (BadRequestError, 400, "bad_request"),
        (UnauthorizedError, 401, "unauthorized"),
        (ForbiddenError, 403, "forbidden"),
        (NotFoundError, 404, "not_found"),
        (ConflictError, 409, "conflict"),
        (UnprocessableError, 422, "unprocessable"),
        (UpstreamUnavailableError, 503, "upstream_unavailable"),
    ],
)
def test_generic_subclass_table(cls: type[AppError], status: int, code: str) -> None:
    assert issubclass(cls, AppError)
    e = cls()
    assert e.status_code == status
    assert e.code == code


def test_upstream_unavailable_message_matches_trd() -> None:
    assert (
        UpstreamUnavailableError().message
        == "The assistant is temporarily unavailable, please try again."
    )


def test_overrides_are_per_instance() -> None:
    a = NotFoundError("Chat gone.", code="chat_missing", details={"k": 1})
    b = NotFoundError()
    b.details["x"] = 1
    c = NotFoundError()
    assert a.message == "Chat gone."
    assert a.code == "chat_missing"
    assert a.details == {"k": 1}
    assert a.status_code == 404
    assert b.code == "not_found"
    assert b.message == "This item doesn't exist or you don't have access."
    assert c.details == {}
    assert NotFoundError.default_code == "not_found"


def test_error_body_schema() -> None:
    assert ErrorBody(code="c", message="m", request_id="r").model_dump() == {
        "code": "c",
        "message": "m",
        "request_id": "r",
        "details": {},
    }
    with pytest.raises(ValidationError):
        ErrorBody(code="c", message="m")  # type: ignore[call-arg]


def test_resolve_request_id_prefers_state() -> None:
    token = request_id_var.set("ctx-1")
    try:
        assert resolve_request_id(_request({"request_id": "st-1"})) == "st-1"
    finally:
        request_id_var.reset(token)


def test_resolve_request_id_falls_back_to_context_var() -> None:
    token = request_id_var.set("ctx-1")
    try:
        assert resolve_request_id(_request({})) == "ctx-1"
    finally:
        request_id_var.reset(token)


def test_resolve_request_id_generates_when_missing() -> None:
    assert re.match(r"^[0-9a-f]{32}$", resolve_request_id(_request({})))
