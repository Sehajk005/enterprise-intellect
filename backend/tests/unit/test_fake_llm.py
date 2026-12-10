"""Unit tests for the scripted LLM fake (spec 3.2.1, tests 22-27)."""

import pytest

from app.core.config import get_settings
from app.core.errors import UpstreamUnavailableError
from app.core.usage import UsageEvent
from app.models.enums import UsageKind
from app.providers.fake_llm import FakeLLMProvider, LLMCall
from app.providers.llm import LLMProvider


class _Recorder:
    def __init__(self) -> None:
        self.events: list[UsageEvent] = []

    async def record(self, event: UsageEvent) -> None:
        self.events.append(event)


async def _stream(
    fake: FakeLLMProvider, rec: _Recorder, kind: UsageKind = UsageKind.ANSWER
) -> list[str]:
    return [c async for c in fake.stream(system="sys", user="usr", kind=kind, usage=rec)]


# 22
async def test_fake_returns_scripted_replies_in_order_and_records_calls() -> None:
    fake = FakeLLMProvider(temperature=0.2)
    fake.script("one", "two")
    rec = _Recorder()

    a = await fake.generate(
        system="s1", user="u1", kind=UsageKind.REWRITE, usage=rec, temperature=0.0
    )
    b = await fake.generate(system="s2", user="u2", kind=UsageKind.ANSWER, usage=rec)

    assert (a, b) == ("one", "two")
    assert fake.calls == [
        LLMCall("generate", UsageKind.REWRITE, "s1", "u1", 0.0),
        LLMCall("generate", UsageKind.ANSWER, "s2", "u2", 0.2),
    ]


# 23
async def test_fake_stream_chunks() -> None:
    fake = FakeLLMProvider()
    rec = _Recorder()
    fake.script("Annual leave is 22 days.")
    chunks = await _stream(fake, rec)
    assert len(chunks) > 1
    assert "".join(chunks) == "Annual leave is 22 days."

    fake.script(["A", "B", "C"])
    assert await _stream(fake, rec) == ["A", "B", "C"]


# 24
async def test_fake_scripted_errors() -> None:
    fake = FakeLLMProvider()
    rec = _Recorder()
    fake.script(UpstreamUnavailableError(), ["A", UpstreamUnavailableError()])

    with pytest.raises(UpstreamUnavailableError):
        await fake.generate(system="s", user="u", kind=UsageKind.ANSWER, usage=rec)
    assert rec.events == []

    agen = fake.stream(system="s", user="u", kind=UsageKind.ANSWER, usage=rec)
    assert await anext(agen) == "A"
    with pytest.raises(UpstreamUnavailableError):
        await anext(agen)
    assert rec.events == []


# 25
async def test_fake_default_reply_and_zero_call_assertion() -> None:
    fake = FakeLLMProvider(default_reply="dflt")
    assert fake.calls == []

    out = await fake.generate(system="s", user="u", kind=UsageKind.ANSWER, usage=_Recorder())

    assert out == "dflt"
    assert len(fake.calls) == 1


# 26
async def test_fake_records_usage_and_rejects_non_llm_kinds() -> None:
    fake = FakeLLMProvider(model="fm")
    rec = _Recorder()

    await fake.generate(system="s", user="u", kind=UsageKind.REWRITE, usage=rec)
    await _stream(fake, rec)

    assert [e.kind for e in rec.events] == [UsageKind.REWRITE, UsageKind.ANSWER]
    for event in rec.events:
        assert event.model == "fm"
        assert event.input_tokens > 0
        assert event.output_tokens > 0
    with pytest.raises(ValueError, match="not an LLM usage kind"):
        await fake.generate(system="s", user="u", kind=UsageKind.EMBED_QUERY, usage=rec)
    assert len(fake.calls) == 2
    assert len(rec.events) == 2


# 27
def test_fake_satisfies_protocol_and_reads_settings() -> None:
    settings = get_settings()
    fake = FakeLLMProvider.from_settings(settings)

    assert isinstance(fake, LLMProvider)
    assert fake.model == settings.llm_model
    assert fake._temperature == settings.llm_temperature
