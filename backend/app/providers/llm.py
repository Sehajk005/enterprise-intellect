"""LLMProvider interface (FR-3.2-01). No SDK import: implementations live next to it.

``system`` is the SYSTEM part of a prompt and ``user`` the USER part (TRD section 7). The
provider never formats or alters either string. ``temperature=None`` means the configured
default; ``0.0`` is a real value (the rewrite call uses it).
"""

from collections.abc import AsyncIterator
from typing import Final, Protocol, runtime_checkable

from app.core.usage import UsageRecorder
from app.models.enums import UsageKind

LLM_USAGE_KINDS: Final[frozenset[UsageKind]] = frozenset(
    {UsageKind.REWRITE, UsageKind.ANSWER, UsageKind.SUMMARY, UsageKind.KEY_POINTS}
)


def check_llm_kind(kind: UsageKind) -> None:
    """Reject embedding kinds before any upstream call."""
    if kind not in LLM_USAGE_KINDS:
        raise ValueError(f"{kind} is not an LLM usage kind")


@runtime_checkable
class LLMProvider(Protocol):
    @property
    def model(self) -> str: ...

    async def generate(
        self,
        *,
        system: str,
        user: str,
        kind: UsageKind,
        usage: UsageRecorder,
        temperature: float | None = None,
    ) -> str: ...

    def stream(
        self,
        *,
        system: str,
        user: str,
        kind: UsageKind,
        usage: UsageRecorder,
        temperature: float | None = None,
    ) -> AsyncIterator[str]: ...
