import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.errors import (
    GENERIC_500_MESSAGE,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UpstreamUnavailableError,
)
from app.core.logging import JsonFormatter
from app.main import create_app

NOT_FOUND_MSG = "This item doesn't exist or you don't have access."
TRD_UPSTREAM_MSG = "The assistant is temporarily unavailable, please try again."


class _Signup(BaseModel):
    password: str = Field(min_length=10)


async def _deny() -> None:
    raise ForbiddenError()


@pytest.fixture
async def eclient() -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()

    @app.get("/api/v1/_t/not-found")
    async def _nf() -> None:
        raise NotFoundError()

    @app.get("/api/v1/_t/uuid-details")
    async def _uuid_details() -> None:
        raise NotFoundError(details={"document_id": uuid.UUID(int=1)})

    @app.get("/api/v1/_t/custom")
    async def _custom() -> None:
        raise ConflictError(
            "Name taken.", code="duplicate_name", details={"filename": "Secret_Plan.pdf"}
        )

    @app.get("/api/v1/_t/dep")
    async def _dep(_: None = Depends(_deny)) -> None:
        return None

    @app.get("/api/v1/_t/upstream")
    async def _up() -> None:
        raise UpstreamUnavailableError()

    @app.get("/api/v1/_t/boom")
    async def _boom() -> None:
        raise ValueError("secret-detail-xyz")

    @app.get("/api/v1/_t/http")
    async def _http() -> None:
        raise HTTPException(409, detail="Raw detail.", headers={"X-Test": "1"})

    @app.get("/api/v1/_t/items/{n}")
    async def _items(n: int) -> dict[str, int]:
        return {"n": n}

    @app.post("/api/v1/_t/signup")
    async def _signup(body: _Signup) -> dict[str, bool]:
        return {"ok": True}

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _error_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "app.errors"]


def _fmt(rec: logging.LogRecord) -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(JsonFormatter().format(rec))
    return parsed


async def test_not_found_error_returns_trd_shape(eclient: httpx.AsyncClient) -> None:
    r = await eclient.get("/api/v1/_t/not-found")
    assert r.status_code == 404
    assert r.json() == {
        "error": {
            "code": "not_found",
            "message": NOT_FOUND_MSG,
            "request_id": r.headers["X-Request-ID"],
            "details": {},
        }
    }


async def test_app_error_details_with_uuid_serialise(eclient: httpx.AsyncClient) -> None:
    r = await eclient.get("/api/v1/_t/uuid-details")
    assert r.status_code == 404
    assert r.json()["error"]["details"] == {"document_id": str(uuid.UUID(int=1))}


async def test_sent_request_id_appears_in_error_body(eclient: httpx.AsyncClient) -> None:
    r = await eclient.get("/api/v1/_t/not-found", headers={"X-Request-ID": "nf-1"})
    assert r.headers["X-Request-ID"] == "nf-1"
    assert r.json()["error"]["request_id"] == "nf-1"


async def test_app_error_overrides_reach_body(eclient: httpx.AsyncClient) -> None:
    r = await eclient.get("/api/v1/_t/custom")
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "duplicate_name"
    assert err["message"] == "Name taken."
    assert err["details"] == {"filename": "Secret_Plan.pdf"}


async def test_app_error_from_dependency(eclient: httpx.AsyncClient) -> None:
    r = await eclient.get("/api/v1/_t/dep")
    assert r.status_code == 403
    err = r.json()["error"]
    assert err["code"] == "forbidden"
    assert err["request_id"] == r.headers["X-Request-ID"]


async def test_upstream_unavailable_is_503_with_trd_message(eclient: httpx.AsyncClient) -> None:
    r = await eclient.get("/api/v1/_t/upstream", headers={"X-Request-ID": "up-1"})
    assert r.status_code == 503
    err = r.json()["error"]
    assert err["code"] == "upstream_unavailable"
    assert err["message"] == TRD_UPSTREAM_MSG
    assert err["request_id"] == "up-1"
    assert r.headers["X-Request-ID"] == "up-1"


async def test_unhandled_value_error_returns_generic_500(eclient: httpx.AsyncClient) -> None:
    r = await eclient.get("/api/v1/_t/boom")
    assert r.status_code == 500
    assert r.headers["content-type"].startswith("application/json")
    assert r.json() == {
        "error": {
            "code": "internal_error",
            "message": GENERIC_500_MESSAGE,
            "request_id": r.headers["X-Request-ID"],
            "details": {},
        }
    }
    for forbidden in ("ValueError", "secret-detail-xyz", "Traceback", 'File "'):
        assert forbidden not in r.text


async def test_unhandled_error_keeps_request_id_and_logs_traceback_once(
    eclient: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    r = await eclient.get("/api/v1/_t/boom", headers={"X-Request-ID": "err-9"})
    assert r.headers["X-Request-ID"] == "err-9"
    assert r.json()["error"]["request_id"] == "err-9"
    with_exc = [x for x in caplog.records if x.name.startswith("app") and x.exc_info]
    assert len(with_exc) == 1
    rec = with_exc[0]
    assert rec.name == "app.request"
    assert rec.levelno == logging.ERROR
    assert _fmt(rec)["request_id"] == "err-9"


async def test_app_error_logged_once_without_message_or_details(
    eclient: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    await eclient.get("/api/v1/_t/custom", headers={"X-Request-ID": "log-1"})
    records = _error_records(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.INFO
    line = JsonFormatter().format(records[0])
    parsed = json.loads(line)
    assert parsed["code"] == "duplicate_name"
    assert parsed["status"] == 409
    assert parsed["request_id"] == "log-1"
    assert "Secret_Plan.pdf" not in line
    assert "Name taken." not in line


async def test_unknown_route_uses_error_shape(eclient: httpx.AsyncClient) -> None:
    r = await eclient.get("/api/v1/does-not-exist")
    assert r.status_code == 404
    body = r.json()
    assert "detail" not in body
    assert body["error"]["code"] == "not_found"
    assert body["error"]["request_id"] == r.headers["X-Request-ID"]


async def test_wrong_method_uses_error_shape_and_keeps_allow_header(
    eclient: httpx.AsyncClient,
) -> None:
    r = await eclient.post("/api/v1/ping")
    assert r.status_code == 405
    assert "GET" in r.headers["Allow"]
    err = r.json()["error"]
    assert err["code"] == "method_not_allowed"
    assert err["request_id"] == r.headers["X-Request-ID"]


async def test_raw_http_exception_uses_error_shape(eclient: httpx.AsyncClient) -> None:
    r = await eclient.get("/api/v1/_t/http")
    assert r.status_code == 409
    assert r.headers["X-Test"] == "1"
    err = r.json()["error"]
    assert err["code"] == "http_error"
    assert err["message"] == "Raw detail."
    assert err["request_id"] == r.headers["X-Request-ID"]


async def test_request_validation_error_shape(eclient: httpx.AsyncClient) -> None:
    r = await eclient.get("/api/v1/_t/items/abc")
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_error"
    assert err["message"] == "Some fields are missing or invalid."
    fields = err["details"]["fields"]
    assert fields[0]["field"] == "path.n"
    for f in fields:
        assert set(f) == {"field", "message"}


async def test_validation_error_never_echoes_input(eclient: httpx.AsyncClient) -> None:
    # pragma: allowlist nextline secret
    r = await eclient.post("/api/v1/_t/signup", json={"password": "short-pw1"})
    assert r.status_code == 422
    body = r.json()
    assert body["error"]["code"] == "validation_error"
    assert "short-pw1" not in r.text
    assert '"input"' not in r.text
    assert '"ctx"' not in r.text
    assert body["error"]["details"]["fields"][0]["field"] == "body.password"
