"""Health checks: run injected probes with a timeout; never raise for a probe failure."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from app.schemas.health import HealthOut, HealthStatus

Probe = Callable[[], Awaitable[object]]
PROBE_TIMEOUT_SECONDS: float = 3.0
logger = logging.getLogger("app.health")


class HealthService:
    def __init__(
        self, db_probe: Probe, vector_probe: Probe, *, timeout_s: float | None = None
    ) -> None:
        self._db_probe = db_probe
        self._vector_probe = vector_probe
        self._timeout_s = PROBE_TIMEOUT_SECONDS if timeout_s is None else timeout_s

    async def check(self) -> HealthOut:
        postgres, pinecone = await asyncio.gather(
            self._run("postgres", self._db_probe), self._run("pinecone", self._vector_probe)
        )
        return HealthOut(postgres=postgres, pinecone=pinecone)

    async def _run(self, component: str, probe: Probe) -> HealthStatus:
        try:
            async with asyncio.timeout(self._timeout_s):
                await probe()
            return "ok"
        except Exception as exc:  # noqa: BLE001  (any probe failure means "error")
            # Only the class name: driver messages can carry hosts, users or DETAIL text.
            logger.warning(
                "health check failed",
                extra={"component": component, "error_type": type(exc).__name__},
            )
            return "error"
