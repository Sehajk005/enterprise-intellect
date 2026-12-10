"""Live Gemini LLM checks (spec 3.2.1, test 30).

Deselected by default (``-m "not live"``). Run with a real key exported in the shell:
``GEMINI_API_KEY=... uv run pytest -m live tests/integration/test_gemini_llm_live.py``
"""

import os

import pytest

from app.core.config import get_settings
from app.core.usage import UsageEvent
from app.models.enums import UsageKind
from app.providers import get_llm_provider

pytestmark = pytest.mark.live

_PLACEHOLDER = "test-gemini-key"  # pragma: allowlist secret


class _Recorder:
    def __init__(self) -> None:
        self.events: list[UsageEvent] = []

    async def record(self, event: UsageEvent) -> None:
        self.events.append(event)


@pytest.fixture(autouse=True)
def _require_real_key() -> None:
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key or key == _PLACEHOLDER:
        pytest.skip("GEMINI_API_KEY is not a real key; export one in the shell to run live tests")


async def test_live_generate_returns_text_and_records_usage() -> None:
    provider = get_llm_provider(get_settings())
    rec = _Recorder()

    text = await provider.generate(
        system="Reply with one word.",
        user="Say ok.",
        kind=UsageKind.REWRITE,
        usage=rec,
        temperature=0.0,
    )

    assert text.strip()
    assert len(rec.events) == 1
    assert rec.events[0].input_tokens > 0


async def test_live_stream_yields_text_and_records_usage() -> None:
    provider = get_llm_provider(get_settings())
    rec = _Recorder()

    chunks = [
        c
        async for c in provider.stream(
            system="Reply with one word.", user="Say ok.", kind=UsageKind.ANSWER, usage=rec
        )
    ]

    assert any(c.strip() for c in chunks)
    assert len(rec.events) == 1
    assert rec.events[0].input_tokens > 0
