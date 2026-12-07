"""Unit tests for BodyLimitMiddleware's 413 message (spec 2.4.1, WR-04)."""

import json

import httpx
import pytest
from starlette.types import Message, Receive, Send
from starlette.types import Scope as AsgiScope

from app.core import config
from app.core.body_limit import BodyLimitMiddleware
from app.ingestion.file_validation import unsupported_message
from app.main import MULTIPART_OVERHEAD_BYTES, create_app

_PATH = "/api/v1/admin/documents"


def _asgi_scope(headers: list[tuple[bytes, bytes]]) -> AsgiScope:
    return {
        "type": "http",
        "method": "POST",
        "path": _PATH,
        "query_string": b"",
        "headers": headers,
    }


@pytest.mark.parametrize("mode", ["declared", "streamed"])
async def test_WR_04_body_limit_413_uses_configured_message(mode: str) -> None:
    chunks: list[Message] = []
    if mode == "declared":
        headers = [(b"content-length", b"500")]
        chunks.append({"type": "http.request", "body": b"", "more_body": False})
    else:
        headers = []
        for i in range(3):
            chunks.append({"type": "http.request", "body": b"x" * 60, "more_body": i < 2})

    async def receive() -> Message:
        if chunks:
            return chunks.pop(0)
        return {"type": "http.disconnect"}

    async def stub_app(scope: AsgiScope, receive: Receive, send: Send) -> None:
        if mode == "declared":
            raise AssertionError("must not be reached")
        while True:
            message = await receive()
            if not message.get("more_body", False):
                break

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    mw = BodyLimitMiddleware(stub_app, max_body_size=100, message=unsupported_message(20))
    await mw(_asgi_scope(headers), receive, send)

    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 413
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    payload = json.loads(body)
    assert payload["error"]["code"] == "unsupported_file"
    assert payload["error"]["message"] == (
        "Only PDF, DOCX and TXT files up to 20 MB are supported."
    )
    assert "10 MB" not in body.decode()


async def test_WR_04_create_app_body_cap_message_follows_MAX_UPLOAD_MB(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MAX_UPLOAD_MB", "3")
    config.get_settings.cache_clear()
    app = create_app()
    body = b"x" * (3 * 1024 * 1024 + MULTIPART_OVERHEAD_BYTES + 1)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            _PATH,
            content=body,
            headers={"Content-Type": "multipart/form-data; boundary=x"},
        )
    assert r.status_code == 413
    error = r.json()["error"]
    assert error["code"] == "unsupported_file"
    assert error["message"] == unsupported_message(3)
    assert "3 MB" in error["message"]
    assert error["request_id"]
