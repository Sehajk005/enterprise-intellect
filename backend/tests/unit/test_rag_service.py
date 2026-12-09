"""Spec 3.2.8 plan tests 1-4: the title helper and the layering of ``app/services/rag.py``."""

import ast
from pathlib import Path

from app.services.rag import TITLE_MAX_CHARS, chat_title_from

RAG_FILE = Path(__file__).resolve().parents[2] / "app" / "services" / "rag.py"
FORBIDDEN_PREFIXES = (
    "sqlalchemy",
    "pinecone",
    "google",
    "app.core.db",
    "app.providers.gemini_llm",
    "app.providers.gemini_embeddings",
    "app.providers.fake_",
)


# 1
def test_title_short_question_kept_FR_3_2_09() -> None:
    assert chat_title_from("  How many   leave days?\n") == "How many leave days?"


# 2
def test_title_long_question_trimmed_to_about_60_chars_FR_3_2_09() -> None:
    spaced = ("alpha bravo charlie delta echo foxtrot golf hotel india " * 3)[:150]
    word = "x" * 100
    exact = "ab " * 19 + "abc"
    assert (len(spaced), len(exact), TITLE_MAX_CHARS) == (150, 60, 60)

    spaced_title = chat_title_from(spaced)
    word_title = chat_title_from(word)

    assert spaced_title is not None and word_title is not None
    for title in (spaced_title, word_title):
        assert len(title) <= 60
        assert title.endswith("…")
    head = spaced_title[:-1]
    assert spaced.startswith(head + " ")  # a prefix that ends at a whole word
    assert len(spaced_title) >= 41
    assert word_title == word[:59] + "…"
    assert chat_title_from(exact) == exact


# 3
def test_title_blank_question_gives_none() -> None:
    assert chat_title_from("   \n\t") is None


def _imported(source: str) -> list[str]:
    """Every imported module of a file in ``app/services``, relative imports resolved."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            parts = ["app", "services"][: 3 - node.level] if node.level else []
            base = ".".join([*parts, *([node.module] if node.module else [])])
            found.append(base)
            if base != "app.providers":
                found += [f"{base}.{a.name}" for a in node.names]
    return found


def _violations(source: str) -> list[str]:
    return [
        module
        for module in _imported(source)
        if module == "app.providers"  # the package holds the factories
        or any(
            module == p or module.startswith(p if p.endswith("_") else p + ".")
            for p in FORBIDDEN_PREFIXES
        )
    ]


# 4
def test_rag_service_layering() -> None:
    assert _violations(RAG_FILE.read_text(encoding="utf-8")) == []
    # positive control
    bad = "from sqlalchemy import select\nfrom ..providers import get_llm_provider\n"
    bad += "from app.providers.fake_llm import FakeLLMProvider\n"
    assert len(_violations(bad)) >= 3
