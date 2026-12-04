"""Unit tests for 2.1.4: JobRunner, JobContext, BackgroundTasks implementation, factory."""

import asyncio
import io
import json
import re
import uuid
from pathlib import Path
from typing import Any, Self, cast

import pytest
from fastapi import BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import providers
from app.core.config import get_settings
from app.core.logging import configure_logging, get_request_id, request_id_var
from app.providers.jobs import BackgroundTasksJobRunner, JobContext


class FakeSession:
    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0
        self.closes = 0

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1

    async def close(self) -> None:
        self.closes += 1

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


class FakeSessionmaker:
    def __init__(self) -> None:
        self.sessions: list[FakeSession] = []

    def __call__(self) -> FakeSession:
        s = FakeSession()
        self.sessions.append(s)
        return s


def make_sm() -> tuple[FakeSessionmaker, async_sessionmaker[AsyncSession]]:
    fake = FakeSessionmaker()
    return fake, cast("async_sessionmaker[AsyncSession]", fake)


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def __call__(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append((args, kwargs))


def lines(buf: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(x) for x in buf.getvalue().splitlines() if x.strip()]


def job_lines(buf: io.StringIO) -> list[dict[str, Any]]:
    return [x for x in lines(buf) if x["logger"] == "app.providers.jobs"]


async def test_enqueue_defers_job_until_background_tasks_run():
    _, sm = make_sm()
    bt = BackgroundTasks()
    job = Recorder()
    BackgroundTasksJobRunner(bt, sm).enqueue(job, uuid.uuid4())
    assert job.calls == []
    assert len(bt.tasks) == 1
    await bt()
    assert len(job.calls) == 1


async def test_job_receives_context_then_ids_only():
    _, sm = make_sm()
    bt = BackgroundTasks()
    job = Recorder()
    id1, id2 = uuid.uuid4(), uuid.uuid4()
    token = request_id_var.set("rid-unit-2")
    try:
        BackgroundTasksJobRunner(bt, sm).enqueue(job, id1, id2)
    finally:
        request_id_var.reset(token)
    await bt()
    ((args, kwargs),) = job.calls
    assert kwargs == {}
    assert len(args) == 3
    ctx = args[0]
    assert isinstance(ctx, JobContext)
    assert args[1:] == (id1, id2)
    assert ctx.request_id == "rid-unit-2"
    assert ctx.sessionmaker is sm


class _Session:
    pass


@pytest.mark.parametrize(
    "bad",
    ["0b6e7c0a-str-uuid-secret", 42, object(), {"doc_id": "secret"}, _Session()],
)
async def test_enqueue_rejects_non_uuid_arguments(bad: Any):
    _, sm = make_sm()
    bt = BackgroundTasks()
    runner = BackgroundTasksJobRunner(bt, sm)
    with pytest.raises(TypeError) as exc:
        runner.enqueue(Recorder(), bad)  # type: ignore[arg-type]
    assert type(bad).__name__ in str(exc.value)
    assert repr(bad) not in str(exc.value)
    assert len(bt.tasks) == 0
    with pytest.raises(TypeError):
        runner.enqueue(Recorder(), uuid.uuid4(), "x")  # type: ignore[arg-type]
    assert len(bt.tasks) == 0


async def boom_job(ctx: JobContext, *ids: uuid.UUID) -> None:
    raise RuntimeError("boom")


async def test_job_exception_logged_with_request_id_and_swallowed():
    buf = io.StringIO()
    configure_logging("INFO", stream=buf)
    _, sm = make_sm()
    bt = BackgroundTasks()
    calls = {"n": 0}

    async def failing(ctx: JobContext, *ids: uuid.UUID) -> None:
        calls["n"] += 1
        raise RuntimeError("boom")

    the_id = uuid.uuid4()
    token = request_id_var.set("rid-unit-4")
    try:
        BackgroundTasksJobRunner(bt, sm).enqueue(failing, the_id)
    finally:
        request_id_var.reset(token)
    await bt()
    failed = [x for x in job_lines(buf) if x["message"] == "job failed"]
    assert len(failed) == 1
    rec = failed[0]
    assert rec["level"] == "ERROR"
    assert rec["request_id"] == "rid-unit-4"
    assert rec["job"].endswith("failing")
    assert rec["job_ids"] == [str(the_id)]
    assert isinstance(rec["latency_ms"], int | float)
    assert "RuntimeError" in rec["exception"]
    assert calls["n"] == 1


async def test_failing_job_does_not_stop_later_jobs():
    _, sm = make_sm()
    bt = BackgroundTasks()
    runner = BackgroundTasksJobRunner(bt, sm)
    later = Recorder()
    runner.enqueue(boom_job)
    runner.enqueue(later)
    await bt()
    assert len(later.calls) == 1


async def test_successful_job_logs_started_and_finished():
    buf = io.StringIO()
    configure_logging("INFO", stream=buf)
    _, sm = make_sm()
    bt = BackgroundTasks()
    the_id = uuid.uuid4()
    token = request_id_var.set("rid-unit-6")
    try:
        BackgroundTasksJobRunner(bt, sm).enqueue(Recorder(), the_id)
    finally:
        request_id_var.reset(token)
    await bt()
    recs = job_lines(buf)
    assert [r["message"] for r in recs] == ["job started", "job finished"]
    standard = {"timestamp", "level", "logger", "message", "request_id"}
    for r in recs:
        assert r["level"] == "INFO"
        assert r["request_id"] == "rid-unit-6"
        assert r["job_ids"] == [str(the_id)]
        assert "job" in r
    assert set(recs[0]) == standard | {"job", "job_ids"}
    assert set(recs[1]) == standard | {"job", "job_ids", "latency_ms"}


async def test_request_id_context_restored_after_job():
    _, sm = make_sm()
    seen: list[str | None] = []

    async def reads(ctx: JobContext, *ids: uuid.UUID) -> None:
        seen.append(get_request_id())

    for job in (reads, boom_job):
        bt = BackgroundTasks()
        token = request_id_var.set("rid-unit-7")
        try:
            BackgroundTasksJobRunner(bt, sm).enqueue(job)
        finally:
            request_id_var.reset(token)
        assert get_request_id() is None
        await bt()
        assert get_request_id() is None
    assert seen == ["rid-unit-7"]


async def test_job_enqueued_without_request_id_gets_generated_one():
    buf = io.StringIO()
    configure_logging("INFO", stream=buf)
    _, sm = make_sm()
    bt = BackgroundTasks()
    job = Recorder()
    BackgroundTasksJobRunner(bt, sm).enqueue(job)
    await bt()
    ctx = job.calls[0][0][0]
    assert re.fullmatch(r"[0-9a-f]{32}", ctx.request_id)
    started = [x for x in job_lines(buf) if x["message"] == "job started"]
    assert started[0]["request_id"] == ctx.request_id


async def test_cancelled_error_is_not_swallowed():
    _, sm = make_sm()
    bt = BackgroundTasks()

    async def cancelled(ctx: JobContext, *ids: uuid.UUID) -> None:
        raise asyncio.CancelledError

    token = request_id_var.set("rid-unit-9")
    try:
        BackgroundTasksJobRunner(bt, sm).enqueue(cancelled)
    finally:
        request_id_var.reset(token)
    with pytest.raises(asyncio.CancelledError):
        await bt()
    assert get_request_id() is None


async def test_context_session_commits_on_success_and_rolls_back_on_error():
    fake, sm = make_sm()
    ctx = JobContext("r", sm)
    async with ctx.session():
        pass
    s = fake.sessions[0]
    assert (s.commits, s.rollbacks, s.closes) == (1, 0, 1)
    with pytest.raises(ValueError):
        async with ctx.session():
            raise ValueError("x")
    s2 = fake.sessions[1]
    assert (s2.commits, s2.rollbacks, s2.closes) == (0, 1, 1)


async def test_each_session_call_opens_a_new_session():
    fake, sm = make_sm()
    ctx = JobContext("r", sm)
    async with ctx.session() as a:
        pass
    async with ctx.session() as b:
        pass
    assert a is not b
    assert len(fake.sessions) == 2


async def test_factory_returns_background_tasks_runner():
    _, sm = make_sm()
    bt = BackgroundTasks()
    runner = providers.get_job_runner(get_settings(), background_tasks=bt, sessionmaker=sm)
    assert isinstance(runner, BackgroundTasksJobRunner)
    runner.enqueue(Recorder())
    assert len(bt.tasks) == 1


def test_runner_implementation_referenced_only_in_providers():
    app_dir = Path(__file__).resolve().parents[2] / "app"
    found: set[str] = set()
    for path in app_dir.rglob("*.py"):
        if "BackgroundTasksJobRunner" in path.read_text(encoding="utf-8"):
            found.add(path.relative_to(app_dir).as_posix())
    assert {"providers/jobs.py", "providers/__init__.py"} <= found
    assert all(p.startswith("providers/") for p in found), found
