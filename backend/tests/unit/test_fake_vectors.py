"""Spec 2.1.5, tests 15-16 and eval cases EV-06..EV-10, EV-16: the fake vector index and the
fake embedder working together, including the factory-built pair (isolation substrate)."""

import hashlib
import math
import re
import uuid

import pytest

import app.providers.fake_vectors as fake_vectors_module
import tests.fakes as tests_fakes
import tests.fakes.vector_index as tests_vector_index
from app.core.config import get_settings
from app.core.errors import UpstreamUnavailableError
from app.core.usage import UsageEvent
from app.providers import get_embedding_provider, get_vector_index
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.vectors import IndexRecord, VectorIndex
from app.repositories.vectors import personal_namespace_for


class _Recorder:
    def __init__(self) -> None:
        self.events: list[UsageEvent] = []

    async def record(self, event: UsageEvent) -> None:
        self.events.append(event)


def _slot(token: str, dimension: int) -> int:
    return int.from_bytes(hashlib.sha256(token.encode("utf-8")).digest()[:8], "big") % dimension


def _assert_distinct_slots(texts: list[str], dimension: int = 3072) -> None:
    tokens = {t for text in texts for t in re.findall(r"\w+", text.casefold())}
    assert len({_slot(t, dimension) for t in tokens}) == len(tokens)


async def _put(
    emb: FakeEmbeddingProvider,
    idx: InMemoryVectorIndex,
    namespace: str,
    record_id: str,
    text: str,
    **metadata: str,
) -> None:
    vector = (await emb.embed_documents([text], usage=_Recorder()))[0]
    await idx.upsert(namespace, [IndexRecord(record_id, vector, {"text": text, **metadata})])


# 15 (EV-09)
def test_fake_vector_index_is_one_class_reexported_for_tests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert tests_vector_index.InMemoryVectorIndex is fake_vectors_module.InMemoryVectorIndex
    assert tests_vector_index.Call is fake_vectors_module.Call
    assert tests_fakes.InMemoryVectorIndex is fake_vectors_module.InMemoryVectorIndex
    monkeypatch.setenv("EMBEDDING_DIM", "8")
    get_settings.cache_clear()
    index = InMemoryVectorIndex.from_settings(get_settings())
    assert index.dimension == 8
    assert isinstance(index, VectorIndex)
    assert type(get_vector_index(get_settings())) is InMemoryVectorIndex


# 16
async def test_FR_2_1_08_fakes_together_rank_by_cosine_within_one_namespace() -> None:
    emb = FakeEmbeddingProvider(dimension=64)
    idx = InMemoryVectorIndex(dimension=64)
    fact1 = "annual leave days policy"
    fact2 = "laptop encryption rules"
    fact3 = "annual leave days policy"  # same words, but in the other org
    _assert_distinct_slots([fact1, fact2], 64)
    await _put(emb, idx, "org_A_kb", "a#1", fact1)
    await _put(emb, idx, "org_A_kb", "a#2", fact2)
    await _put(emb, idx, "org_B_kb", "b#1", fact3)

    question = await emb.embed_query("annual leave days policy", usage=_Recorder())
    matches = await idx.query("org_A_kb", question, 5)

    assert matches[0].id == "a#1"
    assert matches[0].score == pytest.approx(1.0, abs=1e-9)
    assert {m.id for m in matches} == {"a#1", "a#2"}
    assert idx.calls_of("query")[0].namespace == "org_A_kb"


# EV-03
async def test_factory_built_embedder_and_index_fit_each_other() -> None:
    s = get_settings()
    emb = get_embedding_provider(s)
    idx = get_vector_index(s)
    assert isinstance(idx, InMemoryVectorIndex)
    assert emb.dimension == s.embedding_dim == idx.dimension
    assert emb.model == s.embedding_model
    rec = _Recorder()
    ns = f"org_{uuid.uuid4()}_kb"
    vector = (await emb.embed_documents(["Annual leave is 22 days per year"], usage=rec))[0]
    await idx.upsert(ns, [IndexRecord("d#0", vector, {"embedding_model": emb.model})])
    matches = await idx.query(ns, await emb.embed_query("annual leave", usage=rec), 5)
    assert [m.id for m in matches] == ["d#0"]


# EV-06
async def test_fake_scores_can_straddle_the_similarity_gate() -> None:
    s = get_settings()
    emb = get_embedding_provider(s)
    idx = get_vector_index(s)
    assert isinstance(emb, FakeEmbeddingProvider)
    assert isinstance(idx, InMemoryVectorIndex)
    threshold = s.similarity_threshold
    ns = f"org_{uuid.uuid4()}_kb"
    casual = "Employees get 14 days of casual leave per year"  # HR_Leave_Policy_v2.pdf p.2
    annual = "Annual leave is 22 days per year"  # p.4
    notice = "Employee notice period is 45 days"  # p.8
    answerable = "How many casual leave days do employees get?"
    false_premise = "How do I claim my gym allowance?"
    _assert_distinct_slots([casual, annual, notice, answerable, false_premise])
    await _put(emb, idx, ns, "hr#p2", casual)
    await _put(emb, idx, ns, "hr#p4", annual)
    await _put(emb, idx, ns, "hr#p8", notice)

    rec = _Recorder()
    hits = await idx.query(ns, await emb.embed_query(answerable, usage=rec), 5)
    assert hits[0].id == "hr#p2"
    assert hits[0].score == pytest.approx(5 / math.sqrt(72), abs=1e-9)
    assert hits[0].score >= threshold
    assert all(m.score < hits[0].score for m in hits[1:])

    misses = await idx.query(ns, await emb.embed_query(false_premise, usage=rec), 5)
    assert len(misses) == 3
    assert all(m.score == pytest.approx(0.0, abs=1e-12) for m in misses)
    assert all(m.score < threshold for m in misses)


# EV-07
async def test_factory_pair_keeps_org_kb_namespaces_apart() -> None:
    s = get_settings()
    emb = get_embedding_provider(s)
    idx = get_vector_index(s)
    assert isinstance(emb, FakeEmbeddingProvider)
    assert isinstance(idx, InMemoryVectorIndex)
    ns1 = f"org_{uuid.uuid4()}_kb"
    ns2 = f"org_{uuid.uuid4()}_kb"
    fact = "Annual leave is 22 days per year"
    question = "How many annual leave days per year?"
    _assert_distinct_slots([fact, question, "ORG-2-KB-MARKER"])
    await _put(emb, idx, ns1, "org1#0", fact)
    await _put(emb, idx, ns2, "org2#0", "ORG-2-KB-MARKER")

    vector = await emb.embed_query(question, usage=_Recorder())
    org2 = await idx.query(ns2, vector, 10)
    org1 = await idx.query(ns1, vector, 10)

    assert [m.id for m in org2] == ["org2#0"]
    assert all("22 days" not in str(m.metadata) for m in org2)
    assert [m.id for m in org1] == ["org1#0"]  # positive control: the owner's namespace reaches it
    assert org1[0].score == pytest.approx(5 / 7, abs=1e-9)
    assert [c.namespace for c in idx.calls_of("query")] == [ns2, ns1]


# EV-08
async def test_factory_pair_keeps_personal_namespaces_apart() -> None:
    s = get_settings()
    emb = get_embedding_provider(s)
    idx = get_vector_index(s)
    assert isinstance(emb, FakeEmbeddingProvider)
    assert isinstance(idx, InMemoryVectorIndex)
    org, user_a, user_b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ns_a = personal_namespace_for(org, user_a)
    ns_b = personal_namespace_for(org, user_b)
    doc_a, doc_b = str(uuid.uuid4()), str(uuid.uuid4())
    chunk_b = (  # Vendor_Contract_Beta.docx fixture
        "Master Services Agreement VC-2026-0417 between Orbitra Technologies "
        "and Meridian Cold Chain Private Limited"
    )
    chunk_a = "DEADLINE: final report due 30 September 2026"  # Project_Brief_Alpha.pdf fixture
    question = "Who is the supplier in VC-2026-0417 Meridian Cold Chain?"
    _assert_distinct_slots([chunk_a, chunk_b, question])
    await _put(emb, idx, ns_b, "docB#0", chunk_b, doc_id=doc_b)
    await _put(emb, idx, ns_a, "docA#0", chunk_a, doc_id=doc_a)

    vector = await emb.embed_query(question, usage=_Recorder())
    markers = ("VC-2026-0417", "Meridian Cold Chain", "INR 2,160,000", "Hosur")
    filtered = await idx.query(ns_a, vector, 10, {"doc_id": {"$eq": doc_a}})
    unfiltered = await idx.query(ns_a, vector, 10)
    for matches in (filtered, unfiltered):
        assert matches, "user A's own chunk is returned (the check below is not vacuous)"
        for m in matches:
            assert m.metadata["doc_id"] != doc_b
            assert not any(marker in str(m.metadata) for marker in markers)

    own = await idx.query(ns_b, vector, 10)  # positive control
    assert own[0].id == "docB#0"
    assert own[0].score == pytest.approx(6 / math.sqrt(165), abs=1e-9)


# EV-10
async def test_two_factory_calls_give_independent_indexes() -> None:
    s = get_settings()
    first = get_vector_index(s)
    second = get_vector_index(s)
    assert first is not second
    assert isinstance(first, InMemoryVectorIndex)
    assert isinstance(second, InMemoryVectorIndex)
    ns = f"org_{uuid.uuid4()}_kb"
    await first.upsert(ns, [IndexRecord("x#0", [1.0] + [0.0] * (first.dimension - 1), {})])
    assert await second.query(ns, [1.0] + [0.0] * (second.dimension - 1), 5) == []


# EV-16
async def test_failing_factory_index_raises_instead_of_returning_empty() -> None:
    idx = get_vector_index(get_settings())
    assert isinstance(idx, InMemoryVectorIndex)
    idx.fail_with = UpstreamUnavailableError()
    vector = [1.0] + [0.0] * (idx.dimension - 1)
    with pytest.raises(UpstreamUnavailableError):
        await idx.query("org_x_kb", vector, 5)
    with pytest.raises(UpstreamUnavailableError):
        await idx.upsert("org_x_kb", [IndexRecord("x#0", vector, {})])
    with pytest.raises(UpstreamUnavailableError):
        await idx.delete_by_prefix("org_x_kb", "x#")
