"""Scripted in-process LLM for tests and ``PROVIDERS=fake`` (no network, no SDK).

Every call is recorded in ``calls`` (kept in memory for assertions, never logged), so later
specs can assert "zero LLM calls". Replies come from a FIFO queue filled by ``script``; an empty
queue yields ``default_reply``.
"""

import math
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Literal, Self

from app.core.config import Settings
from app.core.usage import UsageEvent, UsageRecorder
from app.models.enums import UsageKind
from app.providers.llm import check_llm_kind

type Reply = str | Sequence[str | BaseException] | BaseException


@dataclass(frozen=True, slots=True)
class LLMCall:
    method: Literal["generate", "stream"]
    kind: UsageKind
    system: str
    user: str
    temperature: float  # the effective value (override or configured default)


class FakeLLMProvider:
    def __init__(
        self,
        *,
        model: str = "fake-llm",
        temperature: float = 0.2,
        default_reply: str = "This is a scripted fake answer.",
    ) -> None:
        self._model = model
        self._temperature = temperature
        self._default_reply = default_reply
        self._queue: list[Reply] = []
        self.calls: list[LLMCall] = []

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(model=settings.llm_model, temperature=settings.llm_temperature)

    @property
    def model(self) -> str:
        return self._model

    def script(self, *replies: Reply) -> None:
        self._queue.extend(replies)

    def _begin(
        self,
        method: Literal["generate", "stream"],
        system: str,
        user: str,
        kind: UsageKind,
        temperature: float | None,
    ) -> Reply:
        check_llm_kind(kind)
        effective = self._temperature if temperature is None else temperature
        self.calls.append(LLMCall(method, kind, system, user, effective))
        return self._queue.pop(0) if self._queue else self._default_reply

    async def _record(
        self, usage: UsageRecorder, kind: UsageKind, system: str, user: str, text: str
    ) -> None:
        await usage.record(
            UsageEvent(
                kind,
                self._model,
                math.ceil((len(system) + len(user)) / 4),
                math.ceil(len(text) / 4),
                0,
            )
        )

    async def generate(
        self,
        *,
        system: str,
        user: str,
        kind: UsageKind,
        usage: UsageRecorder,
        temperature: float | None = None,
    ) -> str:
        reply = self._begin("generate", system, user, kind, temperature)
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, str):
            text = reply
        else:
            parts: list[str] = []
            for item in reply:
                if isinstance(item, BaseException):
                    raise item
                parts.append(item)
            text = "".join(parts)
        await self._record(usage, kind, system, user, text)
        return text

    async def stream(
        self,
        *,
        system: str,
        user: str,
        kind: UsageKind,
        usage: UsageRecorder,
        temperature: float | None = None,
    ) -> AsyncIterator[str]:
        reply = self._begin("stream", system, user, kind, temperature)
        if isinstance(reply, BaseException):
            raise reply
        items: Sequence[str | BaseException]
        if isinstance(reply, str):
            items = re.findall(r"\S+\s*", reply) or [reply]
        else:
            items = reply
        sent: list[str] = []
        for item in items:
            if isinstance(item, BaseException):
                raise item
            sent.append(item)
            yield item
        await self._record(usage, kind, system, user, "".join(sent))
