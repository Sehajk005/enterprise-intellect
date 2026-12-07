"""Structured JSON logging with a per-request ID carried in a context variable."""

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, TextIO

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)


def get_request_id() -> str | None:
    return request_id_var.get()


_STAMP = "_ei_request_id"

_STANDARD_ATTRS = frozenset(
    logging.LogRecord("x", logging.INFO, "", 0, "", None, None).__dict__
) | {"message", "asctime", _STAMP, "request_id"}


_RESERVED = frozenset({"timestamp", "level", "logger", "message", "exception", "stack"})


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        record.message = record.getMessage()
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": record.message,
            "request_id": record.__dict__.get(
                "request_id", record.__dict__.get(_STAMP, get_request_id())
            ),
        }
        for key, value in record.__dict__.items():
            if key in _STANDARD_ATTRS:
                continue
            payload[f"extra_{key}" if key in _RESERVED else key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        if record.stack_info:
            payload["stack"] = self.formatStack(record.stack_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


class JsonStreamHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """Writes to the given stream, or to the current ``sys.stdout`` at emit time."""

    def __init__(self, stream: TextIO | None = None) -> None:
        super().__init__(stream or sys.stdout)
        self._explicit = stream is not None

    def emit(self, record: logging.LogRecord) -> None:
        if not self._explicit:
            self.stream = sys.stdout
        super().emit(record)


_base_factory = logging.getLogRecordFactory()


def _record_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
    """Stamp the current request ID on every record when it is created."""
    record = _base_factory(*args, **kwargs)
    setattr(record, _STAMP, get_request_id())
    return record


def configure_logging(level: str, stream: TextIO | None = None) -> None:
    logging.setLogRecordFactory(_record_factory)
    root = logging.getLogger()
    for h in list(root.handlers):
        if isinstance(h, JsonStreamHandler):
            root.removeHandler(h)
    handler = JsonStreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level)

    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.disabled = True

    # pypdf quotes raw content-stream bytes (document text) in its warnings; never log them.
    pypdf_logger = logging.getLogger("pypdf")
    pypdf_logger.setLevel(logging.CRITICAL)
    pypdf_logger.propagate = False
