"""HTTP-level checks for upload validation (spec 2.2.1) through a throwaway route."""

import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import Request

from app.core.config import get_settings
from app.ingestion.file_validation import validate_upload
from app.main import create_app

SEED = Path(__file__).resolve().parents[2] / "seed_docs"
MB = 1024 * 1024
MSG = "Only PDF, DOCX and TXT files up to 10 MB are supported."
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + bytes(17)


@pytest.fixture
async def vclient() -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()

    @app.post("/api/v1/_t/validate")
    async def _validate(request: Request) -> dict[str, Any]:
        body = await request.body()
        d = validate_upload(body, max_upload_mb=get_settings().max_upload_mb)
        return {"kind": d.kind.value, "mime_type": d.mime_type, "size_bytes": d.size_bytes}

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _shape(r: httpx.Response, code: str = "unsupported_file") -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": MSG,
            "request_id": r.headers["X-Request-ID"],
            "details": {},
        }
    }


async def test_AC_2_2_01_png_as_pdf_over_http_is_415_trd_shape(
    vclient: httpx.AsyncClient,
) -> None:
    r = await vclient.post(
        "/api/v1/_t/validate",
        content=PNG,
        headers={
            "Content-Type": "application/pdf",
            "Content-Disposition": 'attachment; filename="leave.pdf"',
        },
    )
    assert r.status_code == 415
    assert r.json() == _shape(r)


async def test_AC_2_2_01_11_mb_over_http_is_413_trd_shape(vclient: httpx.AsyncClient) -> None:
    r = await vclient.post("/api/v1/_t/validate", content=b"%PDF-".ljust(11 * MB, b"0"))
    assert r.status_code == 413
    assert r.json() == _shape(r)


async def test_AC_2_2_01_valid_txt_over_http_passes_with_default_limit(
    vclient: httpx.AsyncClient,
) -> None:
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    r = await vclient.post(
        "/api/v1/_t/validate", content=data, headers={"Content-Type": "application/pdf"}
    )
    assert r.status_code == 200
    assert r.json() == {"kind": "txt", "mime_type": "text/plain", "size_bytes": len(data)}


async def test_NFR_2_2_02_rejection_logs_no_file_content(
    vclient: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    r = await vclient.post("/api/v1/_t/validate", content=b"CONFIDENTIAL-MARKER-7731 \xff\xfe")
    assert r.status_code == 415
    marker = "CONFIDENTIAL-MARKER-7731"
    for rec in caplog.records:
        assert marker not in rec.getMessage()
        assert marker not in repr(rec.__dict__)
    errs = [x for x in caplog.records if x.name == "app.errors"]
    assert any(
        getattr(x, "code", None) == "unsupported_file" and getattr(x, "status", None) == 415
        for x in errs
    )
