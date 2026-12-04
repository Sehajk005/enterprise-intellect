"""Unit tests for the shared retry helper (spec 2.1.2, tests 1-9). No network."""

import asyncio
import logging

import pytest

from app.core.errors import UpstreamUnavailableError
from app.core.logging import _record_factory, request_id_var
from app.providers.retry import backoff_delay, with_retries


class _Retryable(Exception):
    pass


def _always(_: BaseException) -> bool:
    return True


def _never(_: BaseException) -> bool:
    return False


class _Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.calls.append(delay)


async def test_with_retries_returns_first_success_without_sleeping() -> None:
    sleeps = _Sleeps()
    calls = 0

    async def op() -> int:
        nonlocal calls
        calls += 1
        return 42

    result = await with_retries(
        op, name="t", model="m", is_retryable=_always, timeout_s=1, sleep=sleeps
    )

    assert result == 42
    assert calls == 1
    assert sleeps.calls == []


async def test_with_retries_retries_retryable_error_then_succeeds() -> None:
    sleeps = _Sleeps()
    calls = 0

    async def op() -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _Retryable("boom")
        return "ok"

    result = await with_retries(
        op,
        name="t",
        model="m",
        is_retryable=_always,
        timeout_s=1,
        sleep=sleeps,
        rand=lambda: 0.5,
    )

    assert result == "ok"
    assert calls == 2
    assert sleeps.calls == [0.5]


async def test_with_retries_gives_up_after_3_attempts_with_upstream_unavailable() -> None:
    sleeps = _Sleeps()
    calls = 0
    last: Exception | None = None

    async def op() -> str:
        nonlocal calls, last
        calls += 1
        last = _Retryable(f"boom {calls}")
        raise last

    with pytest.raises(UpstreamUnavailableError) as exc_info:
        await with_retries(
            op,
            name="t",
            model="m",
            is_retryable=_always,
            timeout_s=1,
            sleep=sleeps,
            rand=lambda: 0.5,
        )

    error = exc_info.value
    assert error.code == "upstream_unavailable"
    assert error.status_code == 503
    assert error.message == "The assistant is temporarily unavailable, please try again."
    assert error.__cause__ is last
    assert calls == 3
    assert sleeps.calls == [0.5, 1.0]


async def test_with_retries_reraises_non_retryable_error_immediately() -> None:
    sleeps = _Sleeps()
    calls = 0
    raised = ValueError("bad")

    async def op() -> str:
        nonlocal calls
        calls += 1
        raise raised

    with pytest.raises(ValueError) as exc_info:
        await with_retries(op, name="t", model="m", is_retryable=_never, timeout_s=1, sleep=sleeps)

    assert exc_info.value is raised
    assert calls == 1
    assert sleeps.calls == []


async def test_with_retries_times_out_each_attempt_and_gives_up() -> None:
    sleeps = _Sleeps()
    started = 0

    async def op() -> str:
        nonlocal started
        started += 1
        await asyncio.Event().wait()
        return "never"

    async with asyncio.timeout(2):
        with pytest.raises(UpstreamUnavailableError):
            await with_retries(
                op, name="t", model="m", is_retryable=_never, timeout_s=0.01, sleep=sleeps
            )

    assert started == 3
    assert len(sleeps.calls) == 2


async def test_with_retries_timeout_then_success() -> None:
    sleeps = _Sleeps()
    started = 0

    async def op() -> str:
        nonlocal started
        started += 1
        if started == 1:
            await asyncio.Event().wait()
        return "ok"

    result = await with_retries(
        op, name="t", model="m", is_retryable=_never, timeout_s=0.01, sleep=sleeps
    )

    assert result == "ok"
    assert started == 2
    assert len(sleeps.calls) == 1


def test_backoff_delay_is_exponential_with_bounded_jitter() -> None:
    assert [backoff_delay(n, rand=lambda: 0.5) for n in (1, 2, 3)] == [0.5, 1.0, 2.0]
    assert [backoff_delay(n, rand=lambda: 0.0) for n in (1, 2, 3)] == [0.25, 0.5, 1.0]
    high = [backoff_delay(n, rand=lambda: 0.999) for n in (1, 2, 3)]
    assert high[0] < 0.75
    assert high[1] < 1.5
    assert high[2] < 3.0


async def test_with_retries_propagates_cancellation_without_retrying() -> None:
    sleeps = _Sleeps()
    started = asyncio.Event()
    attempts = 0

    async def op() -> str:
        nonlocal attempts
        attempts += 1
        started.set()
        await asyncio.Event().wait()
        return "never"

    task = asyncio.create_task(
        with_retries(op, name="t", model="m", is_retryable=_always, timeout_s=30, sleep=sleeps)
    )
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert attempts == 1
    assert sleeps.calls == []


async def test_with_retries_logs_each_attempt_with_request_id_and_no_error_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logging.setLogRecordFactory(_record_factory)
    token = request_id_var.set("req-xyz")
    sleeps = _Sleeps()
    calls = 0

    async def op() -> str:
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise _Retryable("SECRET-MARKER-123 and again SECRET-MARKER-123")
        return "ok"

    try:
        with caplog.at_level(logging.DEBUG):
            result = await with_retries(
                op, name="embed_doc", model="gem", is_retryable=_always, timeout_s=1, sleep=sleeps
            )
    finally:
        request_id_var.reset(token)

    assert result == "ok"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2
    for index, record in enumerate(warnings, start=1):
        assert record.__dict__["operation"] == "embed_doc"
        assert record.__dict__["model"] == "gem"
        assert record.__dict__["attempt"] == index
        assert record.__dict__["max_attempts"] == 3
        assert record.__dict__["error_type"] == "_Retryable"
        assert "retry_in_ms" in record.__dict__
        assert record.__dict__["_ei_request_id"] == "req-xyz"
    for record in caplog.records:
        assert "SECRET-MARKER-123" not in record.getMessage()
        assert "SECRET-MARKER-123" not in repr(record.__dict__)
