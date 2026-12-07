"""Unit tests for the TXT parser (spec 2.2.4)."""

import ast
import logging
from pathlib import Path

import pytest

from app.core.errors import (
    EMPTY_DOCUMENT_MESSAGE,
    UNREADABLE_DOCUMENT_MESSAGE,
    NoTextLayerError,
    UnreadableDocumentError,
)
from app.ingestion import txt_parser
from app.ingestion.headings import clean_line, is_heading_line
from app.ingestion.parsed_document import ParsedDocument
from app.ingestion.txt_parser import MAX_BLOCKS, parse_txt

SEED = Path(__file__).resolve().parents[2] / "seed_docs"
RW = SEED / "Remote_Work_Guidelines.txt"
RW_HEADINGS: tuple[str, ...] = (
    "REMOTE WORK GUIDELINES",
    "1. ELIGIBILITY",
    "2. HYBRID SCHEDULE",
    "3. CORE HOURS",
    "4. HOME OFFICE SUPPORT",
    "5. WORKING FROM ANOTHER COUNTRY",
    "6. EQUIPMENT AND SECURITY",
    "7. HEALTH AND SAFETY",
    "8. REVIEW",
)


def _parse(text: str) -> ParsedDocument:
    return parse_txt(text.encode("utf-8"))


def _triples(doc: ParsedDocument) -> list[tuple[str, str | None, str]]:
    return [(b.kind, b.section, b.text) for b in doc.blocks]


def test_AC_2_2_04_remote_work_sections_found_and_pages_null() -> None:
    doc = parse_txt(RW.read_bytes())
    assert doc.parser == "txt"
    headings = tuple(b.text for b in doc.blocks if b.kind == "heading")
    assert headings == RW_HEADINGS
    assert headings[1:] == RW_HEADINGS[1:]
    assert len(headings[1:]) == 8
    for b in doc.blocks:
        assert b.page is None
        if b.kind == "heading":
            assert b.section == b.text


@pytest.mark.parametrize(
    ("anchor", "heading"),
    [
        ("completed their probation period", "1. ELIGIBILITY"),
        ("3 days a week", "2. HYBRID SCHEDULE"),
        ("between 11:00 and 16:00", "3. CORE HOURS"),
        ("INR 15,000", "4. HOME OFFICE SUPPORT"),
        ("INR 1,000 per month", "4. HOME OFFICE SUPPORT"),
        ("up to 20 days in a calendar year", "5. WORKING FROM ANOTHER COUNTRY"),
        ("at least 30 days in advance", "5. WORKING FROM ANOTHER COUNTRY"),
        ("within 10 days", "6. EQUIPMENT AND SECURITY"),
    ],
)
def test_AC_2_2_04_remote_work_facts_sit_in_their_section(anchor: str, heading: str) -> None:
    doc = parse_txt(RW.read_bytes())
    found = next((b for b in doc.blocks if b.kind == "paragraph" and anchor in b.text), None)
    assert found is not None
    assert found.section == heading
    assert found.page is None


def test_AC_2_2_04_remote_work_exact_block_layout() -> None:
    doc = parse_txt(RW.read_bytes())
    assert len(doc.blocks) == 18
    for i, b in enumerate(doc.blocks):
        assert b.kind == ("heading" if i % 2 == 0 else "paragraph")
    assert _triples(doc)[1] == (
        "paragraph",
        "REMOTE WORK GUIDELINES",
        "Orbitra Technologies - People Operations Effective 1 January 2026",
    )
    assert doc.blocks[7].text == (
        "Everyone is available between 11:00 and 16:00 India Standard Time, whether in the "
        "office or remote. Outside core hours people may arrange their work flexibly with "
        "their team."
    )
    assert "INR 15,000" in doc.blocks[9].text
    assert "The stipend is not repeated" in doc.blocks[9].text
    for b in doc.blocks:
        assert "\n" not in b.text
        assert "\r" not in b.text
        assert "  " not in b.text


def test_FR_2_2_05_blank_lines_split_paragraphs() -> None:
    doc = _parse("Para one line a\nline b\n\nPara two\n")
    assert _triples(doc) == [
        ("paragraph", None, "Para one line a line b"),
        ("paragraph", None, "Para two"),
    ]


def test_FR_2_2_05_repeated_and_whitespace_only_blank_lines() -> None:
    doc = _parse("\n\n  \t \nAlpha text\n\n\n   \nBeta text\n\n")
    assert _triples(doc) == [
        ("paragraph", None, "Alpha text"),
        ("paragraph", None, "Beta text"),
    ]


def test_FR_2_2_05_heading_like_lines_start_flat_sections() -> None:
    text = (
        "Intro words\n\n1. Scope\nApplies to all staff\n\n2.1 Rotation\nChange every 180 days\n\n"
        "Chapter 3: Devices\nLock after 5 minutes\n\nPASSWORDS\nUse 14 characters\n"
    )
    assert _triples(_parse(text)) == [
        ("paragraph", None, "Intro words"),
        ("heading", "1. Scope", "1. Scope"),
        ("paragraph", "1. Scope", "Applies to all staff"),
        ("heading", "2.1 Rotation", "2.1 Rotation"),
        ("paragraph", "2.1 Rotation", "Change every 180 days"),
        ("heading", "Chapter 3: Devices", "Chapter 3: Devices"),
        ("paragraph", "Chapter 3: Devices", "Lock after 5 minutes"),
        ("heading", "PASSWORDS", "PASSWORDS"),
        ("paragraph", "PASSWORDS", "Use 14 characters"),
    ]


def test_FR_2_2_05_heading_inside_a_block_splits_it() -> None:
    assert _triples(_parse("first line\nSECTION TWO\nthird line\n")) == [
        ("paragraph", None, "first line"),
        ("heading", "SECTION TWO", "SECTION TWO"),
        ("paragraph", "SECTION TWO", "third line"),
    ]


def test_FR_2_2_05_non_heading_lines_stay_paragraphs_and_pages_null() -> None:
    lines = [
        "Orbitra Technologies - People Operations",
        "Effective 1 January 2026",
        "THE END.",
        "ABC",
        "A" * 40 + " " + "B" * 40 + "C",
        "Use 14 characters",
    ]
    doc = _parse("\n\n".join(lines) + "\n\nPage one text\n\fPage two text\n")
    assert all(b.kind == "paragraph" and b.section is None and b.page is None for b in doc.blocks)
    assert [b.text for b in doc.blocks[-2:]] == ["Page one text", "Page two text"]
    assert all(b["page"] is None for b in doc.model_dump(mode="json")["blocks"])


def test_NFR_2_2_03_line_endings_give_identical_blocks() -> None:
    base = "TITLE HERE\nline a\nline b\n\nSecond para\n\n1. Next\nBody\n"
    lf = _parse(base)
    assert _parse(base.replace("\n", "\r\n")) == lf
    assert _parse(base.replace("\n", "\r")) == lf
    raw = RW.read_bytes().replace(b"\r\n", b"\n")
    assert parse_txt(raw.replace(b"\n", b"\r\n")) == parse_txt(RW.read_bytes())


def test_utf8_bom_is_stripped() -> None:
    doc = parse_txt(b"\xef\xbb\xbf" + b"REMOTE WORK\n\nBody text\n")
    assert _triples(doc) == [
        ("heading", "REMOTE WORK", "REMOTE WORK"),
        ("paragraph", "REMOTE WORK", "Body text"),
    ]
    assert all("﻿" not in b.text for b in doc.blocks)


def test_non_ascii_text_is_preserved() -> None:
    doc = _parse("ÜBERSICHT\nRésumé policy — naïve café ₹15,000\n")
    assert _triples(doc) == [
        ("heading", "ÜBERSICHT", "ÜBERSICHT"),
        ("paragraph", "ÜBERSICHT", "Résumé policy — naïve café ₹15,000"),
    ]


def test_text_is_cleaned() -> None:
    doc = _parse("Tab\tseparated   words  \n  indented line\n")
    assert _triples(doc) == [("paragraph", None, "Tab separated words indented line")]
    assert all(b.text == clean_line(b.text) for b in doc.blocks)


@pytest.mark.parametrize(
    "data",
    [b"", b"   ", b"\n\n\n", b" \t \r\n \f ", b"\xef\xbb\xbf", b"\xef\xbb\xbf\n  \n"],
)
def test_behaviour_3_txt_without_text_raises_empty_document(data: bytes) -> None:
    with pytest.raises(UnreadableDocumentError) as info:
        parse_txt(data)
    exc = info.value
    assert not isinstance(exc, NoTextLayerError)
    assert exc.code == "unprocessable"
    assert exc.message == EMPTY_DOCUMENT_MESSAGE
    assert exc.details == {"cause": "no_text"}


def test_txt_with_only_a_heading_parses() -> None:
    assert _triples(_parse("SCOPE\n")) == [("heading", "SCOPE", "SCOPE")]


@pytest.mark.parametrize(
    "data",
    [
        b"\xff\xfe" + "Hello policy".encode("utf-16-le"),
        "Secret café clause".encode("latin-1"),
        b"\x80abc",
        RW.read_bytes()[:100] + b"\xc3",
    ],
)
def test_edge_non_utf8_bytes_raise_unreadable(data: bytes) -> None:
    with pytest.raises(UnreadableDocumentError) as info:
        parse_txt(data)
    exc = info.value
    assert exc.code == "unprocessable"
    assert exc.message == UNREADABLE_DOCUMENT_MESSAGE
    assert exc.details == {"cause": "not_utf8"}
    assert exc.__cause__ is None
    assert exc.__context__ is None


def test_block_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    assert MAX_BLOCKS == 20_000
    three = "ONE HEADING\nbody a\n\nbody b\n"
    monkeypatch.setattr(txt_parser, "MAX_BLOCKS", 3)
    assert len(_parse(three).blocks) == 3
    four = "ONE HEADING\nbody a\n\nbody b\n\nbody c\n"
    with pytest.raises(UnreadableDocumentError) as info4:
        _parse(four)
    assert info4.value.message == UNREADABLE_DOCUMENT_MESSAGE
    assert info4.value.details == {"cause": "too_many_blocks"}
    monkeypatch.setattr(txt_parser, "MAX_BLOCKS", 2)
    with pytest.raises(UnreadableDocumentError) as info:
        _parse(three)
    assert info.value.message == UNREADABLE_DOCUMENT_MESSAGE
    assert info.value.details == {"cause": "too_many_blocks"}
    assert info.value.__context__ is None


def test_NFR_2_2_03_parse_is_deterministic() -> None:
    data = RW.read_bytes()
    a = parse_txt(data)
    b = parse_txt(bytes(bytearray(data)))
    assert a == b
    assert a.model_dump_json() == b.model_dump_json()


def test_NFR_2_2_02_parsing_logs_no_document_text(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    parse_txt(RW.read_bytes())
    caught: list[UnreadableDocumentError] = []
    for data in (b"   ", "Secret café clause".encode("latin-1")):
        with pytest.raises(UnreadableDocumentError) as info:
            parse_txt(data)
        caught.append(info.value)
    monkeypatch.setattr(txt_parser, "MAX_BLOCKS", 1)
    with pytest.raises(UnreadableDocumentError) as info:
        _parse("SECRET CLAUSE TEXT\nmore secret clause text\n")
    caught.append(info.value)
    for record in caplog.records:
        blob = (record.getMessage() + repr(record.__dict__)).lower()
        for needle in ("orbitra", "inr 15,000", "ecret clause"):
            assert needle not in blob
    for exc in caught:
        blob = (str(exc) + exc.message + repr(exc.details) + repr(exc.args)).lower()
        assert "ecret" not in blob


def test_parsed_txt_json_shape_matches_backend_schema_5() -> None:
    doc = parse_txt(RW.read_bytes())
    dump = doc.model_dump(mode="json")
    assert set(dump) == {"parser", "blocks"}
    assert dump["parser"] == "txt"
    for b in dump["blocks"]:
        assert set(b) == {"page", "section", "kind", "text"}
        assert b["page"] is None
        assert b["kind"] in {"heading", "paragraph"}
    assert ParsedDocument.model_validate(dump) == doc


def test_txt_parser_layering() -> None:
    path = Path(txt_parser.__file__)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    banned = (
        "logging",
        "sqlalchemy",
        "pinecone",
        "pypdf",
        "docx",
        "app.providers",
        "app.repositories",
        "app.services",
        "app.core.config",
    )
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        for name in names:
            assert not any(name == b or name.startswith(b + ".") for b in banned), name


@pytest.mark.parametrize(
    "line",
    [
        "1. ELIGIBILITY",
        "2.1 Rotation",
        "Section 4 - Devices",
        "REMOTE WORK GUIDELINES",
        "ABC",
        "THE END.",
        "Orbitra Technologies - People Operations",
        "Effective 1 January 2026",
        "WORD " * 18,
        "नीति अवलोकन",
    ],
)
def test_FR_2_2_05_uses_the_shared_heading_rules(line: str) -> None:
    doc = _parse(line + "\n")
    assert len(doc.blocks) == 1
    expected = "heading" if is_heading_line(clean_line(line)) else "paragraph"
    assert doc.blocks[0].kind == expected


@pytest.mark.parametrize(
    "data",
    [b"\xef\xbb\xbf\xef\xbb\xbf", "\u200b\n⁠\n".encode()],
)
def test_invisible_only_text_is_empty(data: bytes) -> None:
    with pytest.raises(UnreadableDocumentError) as exc:
        parse_txt(data)
    assert exc.value.details == {"cause": "no_text"}


def test_mid_file_bom_not_in_section() -> None:
    doc = parse_txt("A\n﻿TITLE LINE\nbody".encode())
    assert [b.section for b in doc.blocks] == [None, "TITLE LINE", "TITLE LINE"]


def test_large_short_line_file_memory_is_bounded() -> None:
    import tracemalloc

    data = b"ab\n" * 350_000  # ~1 MB; the old list-based parser peaked near 36x input
    tracemalloc.start()
    try:
        parse_txt(data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 15_000_000
