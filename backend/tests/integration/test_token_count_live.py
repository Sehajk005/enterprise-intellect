"""Live token estimate check (spec 2.3.1, AC-2.3-01, NFR-2.3-02).

chars / 4 is a conservative upper bound: never below Gemini's count and at most 2x it.
Deselected by default (``-m "not live"``). Run once with a real key exported in the shell:
``GEMINI_API_KEY=... uv run pytest -m live tests/integration/test_token_count_live.py -s``
Prints counts only, never document text.
"""

import os
from pathlib import Path

import pytest
from google import genai

from app.core.config import get_settings
from app.ingestion.tokens import count_tokens
from app.ingestion.txt_parser import parse_txt

pytestmark = pytest.mark.live

_PLACEHOLDER = "test-gemini-key"  # pragma: allowlist secret
SEED = Path(__file__).resolve().parents[2] / "seed_docs" / "Remote_Work_Guidelines.txt"
MAX_RATIO = 2


@pytest.fixture(autouse=True)
def _require_real_key() -> None:
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key or key == _PLACEHOLDER:
        pytest.skip("GEMINI_API_KEY is not a real key; export one in the shell to run live tests")


async def test_live_count_tokens_is_conservative_upper_bound_of_gemini_AC_2_3_01() -> None:
    doc = parse_txt(SEED.read_bytes())
    paragraphs = [b.text for b in doc.blocks if b.kind == "paragraph"]
    longest = sorted(paragraphs, key=len, reverse=True)[:3]
    assert len(longest) == 3
    assert all(len(p) >= 150 for p in longest)

    settings = get_settings()
    client = genai.Client(api_key=settings.gemini_api_key.get_secret_value())
    results: list[tuple[int, int, int]] = []
    for index, p in enumerate(longest, start=1):
        result = await client.aio.models.count_tokens(model=settings.llm_model, contents=p)
        gemini = result.total_tokens
        assert gemini
        estimate = count_tokens(p)
        diff = (estimate - gemini) / gemini
        print(
            f"paragraph {index}: chars={len(p)} estimate={estimate} gemini={gemini} "
            f"diff={diff * 100:+.1f}%"
        )
        results.append((index, estimate, gemini))

    for index, estimate, gemini in results:
        assert estimate >= gemini, f"paragraph {index}: estimate {estimate} below gemini {gemini}"
        assert estimate <= MAX_RATIO * gemini, (
            f"paragraph {index}: estimate {estimate} over {MAX_RATIO}x gemini {gemini}"
        )
