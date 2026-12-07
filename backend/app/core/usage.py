"""Neutral usage-accounting contract shared by providers and the usage repository.

Providers report one ``UsageEvent`` per successful upstream request through a ``UsageRecorder``;
the repository turns events into ``usage_log`` rows. Neither layer imports the other.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from app.models.enums import UsageKind


@dataclass(frozen=True, slots=True)
class UsageEvent:
    kind: UsageKind
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0

    def __post_init__(self) -> None:
        # "embed" (TRD section 4) is rejected: kinds follow the Backend Schema (decision D6).
        object.__setattr__(self, "kind", UsageKind(self.kind))
        for name in ("input_tokens", "output_tokens", "latency_ms"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must not be negative")


class UsageRecorder(Protocol):
    async def record(self, event: UsageEvent) -> None: ...


class CallbackUsageRecorder:
    """UsageRecorder that forwards each event to a bound coroutine function."""

    def __init__(self, callback: Callable[[UsageEvent], Awaitable[object]]) -> None:
        self._callback = callback

    async def record(self, event: UsageEvent) -> None:
        await self._callback(event)
