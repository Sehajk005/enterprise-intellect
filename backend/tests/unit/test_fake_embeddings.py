"""Spec 2.1.5, tests 1-10 (+ EV-05): the fake embedding provider. No network, no DB."""

import hashlib
import math
import re

import pytest

from app.core.config import get_settings
from app.core.errors import UpstreamUnavailableError
from app.core.usage import UsageEvent
from app.models.enums import UsageKind
from app.providers.embeddings import EmbeddingProvider
from app.providers.fake_embeddings import EmbedCall, FakeEmbeddingProvider, fake_vector


class _Recorder:
    def __init__(self) -> None:
        self.events: list[UsageEvent] = []

    async def record(self, event: UsageEvent) -> None:
        self.events.append(event)


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def _slot(token: str, dimension: int) -> int:
    return int.from_bytes(hashlib.sha256(token.encode("utf-8")).digest()[:8], "big") % dimension


def _assert_distinct_slots(texts: list[str], dimension: int = 3072) -> None:
    """Exact-score cases are valid only when no two distinct tokens share a slot."""
    tokens = {t for text in texts for t in re.findall(r"\w+", text.casefold())}
    assert len({_slot(t, dimension) for t in tokens}) == len(tokens)


def _norm(v: list[float]) -> float:
    return math.sqrt(sum(x * x for x in v))


# 1 (EV-01)
async def test_FR_2_1_08_fake_vectors_are_deterministic_and_unit_length() -> None:
    settings = get_settings()
    a = FakeEmbeddingProvider.from_settings(settings)
    b = FakeEmbeddingProvider.from_settings(settings)
    text = "Annual leave is 22 days per year"
    va = (await a.embed_documents([text], usage=_Recorder()))[0]
    vb = (await b.embed_documents([text], usage=_Recorder()))[0]
    assert va == vb
    assert len(va) == 3072
    assert abs(_norm(va) - 1.0) < 1e-9


# 2 (EV-01)
def test_fake_vector_uses_sha256_not_salted_hash() -> None:
    vector = fake_vector("leave", 3072)
    digest = hashlib.sha256(b"leave").digest()
    slot = int.from_bytes(digest[:8], "big") % 3072
    sign = 1.0 if digest[8] % 2 == 0 else -1.0
    nonzero = {i: v for i, v in enumerate(vector) if v != 0.0}
    assert list(nonzero) == [slot]
    assert nonzero[slot] == pytest.approx(sign, abs=1e-12)


# 3 (EV-04)
async def test_fake_similarity_tracks_shared_words() -> None:
    p = FakeEmbeddingProvider()
    texts = ["annual leave days", "laptop encryption rules", "annual leave policy"]
    _assert_distinct_slots(texts)
    rec = _Recorder()

    async def vec(t: str) -> list[float]:
        return (await p.embed_documents([t], usage=rec))[0]

    same = await vec("annual leave days")
    assert _cosine(same, await vec("annual leave days")) == pytest.approx(1.0, abs=1e-9)
    assert await vec("Annual Leave") == await vec("annual leave")
    assert _cosine(same, await vec("laptop encryption rules")) == pytest.approx(0.0, abs=1e-12)
    partial = _cosine(same, await vec("annual leave policy"))
    assert 0.0 < partial < 1.0
    assert partial == pytest.approx(2 / 3, abs=1e-9)


# 4 (EV-04)
async def test_fake_query_and_document_vectors_match_for_same_text() -> None:
    p = FakeEmbeddingProvider()
    rec = _Recorder()
    query = await p.embed_query("x y", usage=rec)
    assert query == (await p.embed_documents(["x y"], usage=rec))[0]


# 5 (EV-02)
@pytest.mark.parametrize("text", ["", "!!!", "   "])
def test_fake_vector_never_all_zero(text: str) -> None:
    first = fake_vector(text, 3072)
    assert first == fake_vector(text, 3072)
    assert len(first) == 3072
    assert all(not math.isnan(x) for x in first)
    assert any(x != 0.0 for x in first)
    assert abs(_norm(first) - 1.0) < 1e-9


# 6 (D6)
async def test_fake_embed_documents_batches_and_records_usage_per_batch() -> None:
    p = FakeEmbeddingProvider(batch_size=2)
    rec = _Recorder()
    texts = ["alpha one", "beta", "gamma delta epsilon", "zeta", "eta theta"]
    vectors = await p.embed_documents(texts, usage=rec)

    assert p.calls == [
        EmbedCall(UsageKind.EMBED_DOC, 2),
        EmbedCall(UsageKind.EMBED_DOC, 2),
        EmbedCall(UsageKind.EMBED_DOC, 1),
    ]
    assert len(rec.events) == 3
    batches = [texts[0:2], texts[2:4], texts[4:5]]
    for event, batch in zip(rec.events, batches, strict=True):
        assert event.kind == UsageKind.EMBED_DOC
        assert event.model == p.model
        assert event.input_tokens == sum(math.ceil(len(t) / 4) for t in batch)
        assert event.output_tokens == 0
    assert vectors == [fake_vector(t, p.dimension) for t in texts]


# 7 (D6)
async def test_fake_embed_query_records_one_embed_query_event() -> None:
    p = FakeEmbeddingProvider()
    rec = _Recorder()
    vector = await p.embed_query("how many leave days", usage=rec)
    assert vector == fake_vector("how many leave days", p.dimension)
    assert [e.kind for e in rec.events] == [UsageKind.EMBED_QUERY]
    assert p.calls == [EmbedCall(UsageKind.EMBED_QUERY, 1)]


# 8
async def test_fake_empty_document_list_returns_empty_without_usage() -> None:
    p = FakeEmbeddingProvider()
    rec = _Recorder()
    assert await p.embed_documents([], usage=rec) == []
    assert p.calls == []
    assert rec.events == []


# 9 (EV-15)
async def test_fake_fail_with_fails_whole_call_without_usage() -> None:
    p = FakeEmbeddingProvider(batch_size=2)
    rec = _Recorder()
    p.fail_with = UpstreamUnavailableError()

    with pytest.raises(UpstreamUnavailableError) as docs:
        await p.embed_documents(["one", "two", "three"], usage=rec)
    assert docs.value.status_code == 503
    assert docs.value.default_code == "upstream_unavailable"
    with pytest.raises(UpstreamUnavailableError):
        await p.embed_query("x", usage=rec)
    assert rec.events == []
    assert len(p.calls) >= 2  # the attempts are recorded

    p.fail_with = None
    vectors = await p.embed_documents(["one", "two", "three"], usage=rec)
    assert len(vectors) == 3
    assert len(rec.events) == 2


# 10
async def test_fake_embedding_provider_satisfies_protocol_and_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert isinstance(FakeEmbeddingProvider(), EmbeddingProvider)
    monkeypatch.setenv("EMBEDDING_DIM", "8")
    monkeypatch.setenv("EMBEDDING_BATCH_SIZE", "3")
    monkeypatch.setenv("EMBEDDING_MODEL", "m-x")
    get_settings.cache_clear()
    p = FakeEmbeddingProvider.from_settings(get_settings())
    assert p.dimension == 8
    assert p.model == "m-x"
    rec = _Recorder()
    vectors = await p.embed_documents([f"t{i}" for i in range(7)], usage=rec)
    assert all(len(v) == 8 for v in vectors)
    assert [c.count for c in p.calls] == [3, 3, 1]


# EV-05
async def test_fake_score_for_question_and_chunk_follows_the_shared_word_formula() -> None:
    chunk = "Annual leave is 22 days per year"  # HR_Leave_Policy_v2.pdf p.4 fixture
    question = "How many annual leave days per year?"
    _assert_distinct_slots([chunk, question])
    p = FakeEmbeddingProvider()
    rec = _Recorder()
    q = await p.embed_query(question, usage=rec)
    c = (await p.embed_documents([chunk], usage=rec))[0]
    assert _cosine(q, c) == pytest.approx(5 / 7, abs=1e-9)
