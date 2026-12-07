"""Live Gemini embedding checks (spec 2.1.2, test 32, EV-07, EV-16).

Deselected by default (``-m "not live"``). Run with a real key exported in the shell:
``GEMINI_API_KEY=... uv run pytest -m live tests/integration/test_gemini_embeddings_live.py``
"""

import math
import os

import pytest

from app.core.config import get_settings
from app.core.usage import UsageEvent
from app.providers import get_embedding_provider

pytestmark = pytest.mark.live

_PLACEHOLDER = "test-gemini-key"  # pragma: allowlist secret

FACTS = [
    (
        "Annual leave is 22 days per year",
        "How many days of annual leave do employees get per year?",
    ),
    ("Laptops auto-lock after 5 minutes", "After how many minutes does a laptop auto-lock?"),
    ("Tier 2 hotel INR 6,500", "What is the hotel limit in a tier-2 city?"),
]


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


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


async def test_live_gemini_embedding_returns_3072_values_AC_2_1_02() -> None:
    provider = get_embedding_provider(get_settings())
    rec = _Recorder()

    query = await provider.embed_query("How many days of annual leave do employees get?", usage=rec)
    docs = await provider.embed_documents(
        ["Annual leave is 22 days.", "Laptops must be encrypted."], usage=rec
    )

    assert len(query) == 3072
    assert len(docs) == 2
    assert all(len(d) == 3072 for d in docs)
    assert docs[0] != docs[1]
    assert len(rec.events) == 2


async def test_live_each_query_ranks_its_own_fact_first() -> None:
    provider = get_embedding_provider(get_settings())
    rec = _Recorder()

    docs = await provider.embed_documents([fact for fact, _ in FACTS], usage=rec)
    for index, (_, question) in enumerate(FACTS):
        vector = await provider.embed_query(question, usage=rec)
        scores = [_cosine(vector, doc) for doc in docs]
        assert scores.index(max(scores)) == index
