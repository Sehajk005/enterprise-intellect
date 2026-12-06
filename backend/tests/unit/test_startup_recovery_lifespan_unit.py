"""Lifespan and composition root of startup recovery, no database (spec 2.4.9, plan W1-W4).

Eval cases: EV-08 (W1, W2, W3), EV-11 (W4). The recovery service is stubbed, so no DB connection
is made; ``AsyncEngine.dispose`` is patched as in test_db.py.
"""

import logging
import re
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core import recovery
from app.core.logging import get_request_id
from app.main import create_app
from app.services.startup_recovery import RecoveryReport, StartupRecoveryService


@pytest.mark.startup_recovery
async def test_lifespan_runs_recovery_once_before_serving(
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # W1 / EV-08
    app = create_app()
    events: list[Any] = []

    async def recorder(received: Any) -> None:
        events.append(("recovery", received))

    monkeypatch.setattr(recovery, "run_startup_recovery", recorder)
    dispose = AsyncMock()
    with patch.object(AsyncEngine, "dispose", dispose):
        async with app.router.lifespan_context(app):
            events.append("body")
        dispose.assert_awaited_once()
    assert events == [("recovery", app), "body"]


@pytest.mark.startup_recovery
async def test_recovery_failure_never_blocks_startup(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:  # W2 / EV-08
    app = create_app()

    async def boom(self: StartupRecoveryService) -> RecoveryReport:
        raise RuntimeError("boom")

    monkeypatch.setattr(StartupRecoveryService, "run", boom)
    caplog.set_level(logging.INFO)
    assert await recovery.run_startup_recovery(app) is None
    errors = [r for r in caplog.records if r.getMessage() == "startup recovery failed"]
    assert len(errors) == 1 and errors[0].levelno == logging.ERROR
    assert get_request_id() is None
    entered = False
    with patch.object(AsyncEngine, "dispose", AsyncMock()):
        async with app.router.lifespan_context(app):
            entered = True
    assert entered


@pytest.mark.startup_recovery
async def test_recovery_uses_app_state_resources_and_a_startup_request_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # W3 / EV-08
    app = create_app()
    storage, index = object(), object()
    app.state.file_storage = storage
    app.state.vector_index = index
    seen: dict[str, Any] = {}

    async def capture(self: StartupRecoveryService) -> RecoveryReport:
        seen["request_id"] = get_request_id()
        seen["storage"] = self._deletion._storage  # type: ignore[attr-defined]
        return RecoveryReport()

    monkeypatch.setattr(StartupRecoveryService, "run", capture)
    try:
        report = await recovery.run_startup_recovery(app)
    finally:
        await app.state.db_engine.dispose()
    assert report == RecoveryReport()
    assert re.fullmatch(r"startup-[0-9a-f]{12}", seen["request_id"])
    assert seen["storage"] is storage
    assert get_request_id() is None


async def test_suite_guard_skips_real_recovery_without_the_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # W4 / EV-11
    app = create_app()
    calls: list[int] = []

    async def spy(self: StartupRecoveryService) -> RecoveryReport:
        calls.append(1)
        return RecoveryReport()

    monkeypatch.setattr(StartupRecoveryService, "run", spy)
    with patch.object(AsyncEngine, "dispose", AsyncMock()):
        async with app.router.lifespan_context(app):
            pass
    assert calls == []
