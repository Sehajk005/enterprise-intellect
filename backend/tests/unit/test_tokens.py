"""Unit tests for the token estimate (spec 2.3.1, FR-2.3-01, NFR-2.3-01)."""

import ast
import math
from pathlib import Path

import pytest

from app.ingestion import text_store
from app.ingestion.parsed_document import Block, ParsedDocument
from app.ingestion.text_store import token_count_of
from app.ingestion.tokens import CHARS_PER_TOKEN, count_tokens
from app.ingestion.txt_parser import parse_txt

BACKEND = Path(__file__).resolve().parents[2]
INGESTION = BACKEND / "app" / "ingestion"


def test_FR_2_3_01_empty_text_is_zero_tokens() -> None:
    assert count_tokens("") == 0


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a", 1),
        ("abc", 1),
        ("abcd", 1),
        ("abcde", 2),
        ("x" * 8, 2),
        ("x" * 9, 3),
        ("x" * 120_000, 30_000),
        ("x" * 120_001, 30_001),
    ],
)
def test_FR_2_3_01_characters_divided_by_4_rounded_up(text: str, expected: int) -> None:
    assert CHARS_PER_TOKEN == 4
    assert count_tokens(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [("₹₹₹₹", 1), ("नमस्ते", 2), ("日本語の文", 2)],
)
def test_FR_2_3_01_counts_code_points_not_bytes(text: str, expected: int) -> None:
    assert count_tokens(text) == expected == math.ceil(len(text) / 4)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("    ", 1), ("\n\n", 1), ("a\n\nb", 1), ("abcd\n\nabcde", 3)],
)
def test_FR_2_3_01_whitespace_counts_as_characters(text: str, expected: int) -> None:
    assert count_tokens(text) == expected


def test_FR_2_3_01_matches_the_length_rule_on_real_text() -> None:
    doc = parse_txt((BACKEND / "seed_docs" / "Remote_Work_Guidelines.txt").read_bytes())
    texts = [b.text for b in doc.blocks]
    texts.append("\n\n".join(texts))
    for t in texts:
        assert count_tokens(t) == math.ceil(len(t) / 4)
        assert count_tokens(t) >= 1


def test_NFR_2_3_01_count_tokens_is_deterministic_and_monotonic() -> None:
    p = "Employees may work remotely up to three days a week with manager approval."
    results = [count_tokens(p) for _ in range(3)]
    assert len(set(results)) == 1
    assert count_tokens(p + "x") >= results[0]
    assert type(results[0]) is int


def test_FR_2_3_01_text_store_token_count_goes_through_count_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def stub(text: str) -> int:
        calls.append(text)
        return 7

    monkeypatch.setattr("app.ingestion.text_store.count_tokens", stub, raising=False)
    doc = ParsedDocument(
        parser="txt",
        blocks=[
            Block(page=None, section=None, kind="paragraph", text="abcd"),
            Block(page=None, section=None, kind="paragraph", text="abcde"),
        ],
    )
    assert token_count_of(doc) == 7
    assert calls == ["abcd\n\nabcde"]
    assert hasattr(text_store, "count_tokens")


def _tree(name: str) -> ast.Module:
    return ast.parse((INGESTION / name).read_text(encoding="utf-8"))


def _assigned_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def test_FR_2_3_01_one_definition_of_the_rule() -> None:
    tokens = _tree("tokens.py")
    store = _tree("text_store.py")
    assert any(isinstance(n, ast.FunctionDef) and n.name == "count_tokens" for n in tokens.body)
    assert "CHARS_PER_TOKEN" in _assigned_names(tokens)
    assert "CHARS_PER_TOKEN" not in _assigned_names(store)
    assert any(
        isinstance(n, ast.ImportFrom)
        and n.module == "app.ingestion.tokens"
        and any(a.name == "count_tokens" for a in n.names)
        for n in store.body
    )


def test_tokens_module_is_pure_and_never_logs() -> None:
    allowed = {"typing", "math"}
    for node in ast.walk(_tree("tokens.py")):
        if isinstance(node, ast.Import):
            assert {a.name.split(".")[0] for a in node.names} <= allowed
        elif isinstance(node, ast.ImportFrom):
            assert node.module is not None
            assert node.module.split(".")[0] in allowed
