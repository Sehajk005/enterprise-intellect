import io
import json
import logging
import sys
import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest

from app.core.logging import (
    JsonFormatter,
    JsonStreamHandler,
    configure_logging,
    request_id_var,
)
from app.main import create_app


def _record(
    msg: str = "hello",
    extra: dict[str, Any] | None = None,
    exc_info: Any = None,
) -> logging.LogRecord:
    return logging.getLogger("t").makeRecord(
        "t", logging.INFO, __file__, 1, msg, (), exc_info, extra=extra
    )


def _fmt(rec: logging.LogRecord) -> dict[str, Any]:
    out = JsonFormatter().format(rec)
    assert "\n" not in out
    parsed: dict[str, Any] = json.loads(out)
    return parsed


def test_formatter_outputs_single_line_json_with_base_keys() -> None:
    parsed = _fmt(_record())
    for key in ("timestamp", "level", "logger", "message", "request_id"):
        assert key in parsed
    assert parsed["level"] == "INFO"
    assert parsed["message"] == "hello"
    assert parsed["request_id"] is None


def test_formatter_includes_request_id_from_context() -> None:
    token = request_id_var.set("rid-1")
    try:
        assert _fmt(_record())["request_id"] == "rid-1"
    finally:
        request_id_var.reset(token)


def test_formatter_includes_extra_fields() -> None:
    parsed = _fmt(_record(extra={"method": "GET", "path": "/x", "status": 200, "latency_ms": 1.5}))
    assert parsed["method"] == "GET"
    assert parsed["path"] == "/x"
    assert parsed["status"] == 200
    assert parsed["latency_ms"] == 1.5
    for key in ("args", "msg", "pathname"):
        assert key not in parsed


def test_formatter_serialises_non_json_values() -> None:
    parsed = _fmt(_record(extra={"when": datetime(2026, 1, 1), "id": uuid.uuid4()}))
    assert isinstance(parsed["when"], str)
    assert isinstance(parsed["id"], str)


def test_formatter_escapes_newlines_and_quotes() -> None:
    msg = 'line1\n{"level":"ERROR"}'
    parsed = _fmt(_record(msg))
    assert parsed["message"] == msg
    assert parsed["level"] == "INFO"


def test_formatter_includes_exception_text() -> None:
    try:
        raise ValueError("bad")
    except ValueError:
        rec = _record(exc_info=sys.exc_info())
    parsed = _fmt(rec)
    assert "ValueError" in str(parsed["exception"])


def test_timestamp_is_utc_iso8601() -> None:
    parsed = _fmt(_record())
    ts = datetime.fromisoformat(str(parsed["timestamp"]))
    assert ts.utcoffset() == timedelta(0)


def test_configure_logging_is_idempotent_and_keeps_foreign_handlers() -> None:
    root = logging.getLogger()
    dummy = logging.Handler()
    root.addHandler(dummy)
    try:
        configure_logging("INFO")
        configure_logging("INFO")
        assert sum(isinstance(h, JsonStreamHandler) for h in root.handlers) == 1
        assert dummy in root.handlers
        assert root.level == logging.INFO
        configure_logging("DEBUG")
        assert root.level == logging.DEBUG
    finally:
        root.removeHandler(dummy)


def test_configure_logging_routes_uvicorn_loggers() -> None:
    buf = io.StringIO()
    configure_logging("INFO", stream=buf)
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        assert lg.handlers == []
        assert lg.propagate is True
    assert logging.getLogger("uvicorn.access").disabled is True
    logging.getLogger("uvicorn.error").info("started")
    line = json.loads(buf.getvalue().strip().splitlines()[-1])
    assert line["message"] == "started"


def test_explicit_request_id_extra_does_not_raise_and_wins() -> None:
    buf = io.StringIO()
    configure_logging("INFO", stream=buf)
    token = request_id_var.set("from-context")
    try:
        logging.getLogger("probe").info("x", extra={"request_id": "explicit"})
    finally:
        request_id_var.reset(token)
    line = json.loads(buf.getvalue().strip().splitlines()[-1])
    assert line["request_id"] == "explicit"


def test_extra_cannot_overwrite_core_keys() -> None:
    parsed = _fmt(_record(extra={"level": "DEBUG", "logger": "fake", "timestamp": "1999"}))
    assert parsed["level"] == "INFO"
    assert parsed["logger"] == "t"
    assert parsed["timestamp"] != "1999"
    assert parsed["extra_level"] == "DEBUG"


def test_create_app_applies_log_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "debug")
    create_app()
    root = logging.getLogger()
    assert root.level == logging.DEBUG
    assert sum(isinstance(h, JsonStreamHandler) for h in root.handlers) == 1
