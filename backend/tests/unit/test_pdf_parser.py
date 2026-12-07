"""Unit tests for the PDF parser and scanned detection (spec 2.2.2)."""

import ast
import io
import logging
import re
import time
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from app.core.errors import (
    AppError,
    NoTextLayerError,
    UnprocessableError,
    UnreadableDocumentError,
)
from app.core.logging import configure_logging
from app.ingestion.headings import clean_line
from app.ingestion.parsed_document import ParsedDocument
from app.ingestion.pdf_parser import MIN_TEXT_CHARS, parse_pdf

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "seed_docs"
EVAL_UPLOADS = ROOT / "eval" / "uploads"
UNREADABLE_MSG = "This document failed to process. The file couldn't be read."
NO_TEXT_MSG = "This PDF has no readable text. Scanned PDFs aren't supported yet."


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _make_pdf(pages: list[list[str]]) -> bytes:
    n = len(pages)
    objs: dict[int, bytes] = {}
    font_id = 3 + 2 * n
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[2] = f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode()
    for i, lines in enumerate(pages):
        pid = 3 + 2 * i
        cid = pid + 1
        objs[pid] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {cid} 0 R >>"
        ).encode()
        if lines:
            body = "BT /F1 10 Tf 40 760 Td\n" + "".join(
                f"({_esc(line)}) Tj 0 -14 Td\n" for line in lines
            )
            body += "ET"
        else:
            body = ""
        data = body.encode("latin-1")
        objs[cid] = f"<< /Length {len(data)} >>\nstream\n".encode() + data + b"\nendstream"
    objs[font_id] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    out = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for num in sorted(objs):
        offsets[num] = len(out)
        out += f"{num} 0 obj\n".encode() + objs[num] + b"\nendobj\n"
    xref = len(out)
    size = font_id + 1
    out += f"xref\n0 {size}\n".encode() + b"0000000000 65535 f \n"
    for num in range(1, size):
        out += f"{offsets[num]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _encrypt(pdf: bytes, user: str, owner: str) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    writer.encrypt(user_password=user, owner_password=owner, algorithm="RC4-128")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _page_text(doc: ParsedDocument, page: int) -> str:
    joined = " ".join(b.text for b in doc.blocks if b.page == page)
    return re.sub(r"\s+", " ", joined).lower()


def _zero_page_pdf() -> bytes:
    buf = io.BytesIO()
    PdfWriter().write(buf)
    return buf.getvalue()


LEAVE_V2 = (SEED / "HR_Leave_Policy_v2.pdf").read_bytes()
CORRUPT_CASES = [
    pytest.param(b"%PDF-1.7\n" + b"\xff\xfe garbage", id="garbage"),
    pytest.param(b"%PDF-", id="header-only"),
    pytest.param(_zero_page_pdf(), id="zero-pages"),
]


def test_AC_2_2_02_leave_policy_v2_blocks_have_correct_page_numbers() -> None:
    doc = parse_pdf(LEAVE_V2)
    expected = {
        2: ["14 days", "casual leave"],
        3: ["sick leave"],
        4: ["22 days"],
        5: ["20 weeks"],
        6: ["bereavement"],
        7: ["orbithr"],
        8: ["45 days"],
        9: ["15 days"],
    }
    for page, anchors in expected.items():
        text = _page_text(doc, page)
        for anchor in anchors:
            assert anchor in text, (page, anchor)


def test_AC_2_2_02_leave_policy_v1_superseded_facts_on_their_pages() -> None:
    doc = parse_pdf((SEED / "HR_Leave_Policy_v1.pdf").read_bytes())
    assert "12 days" in _page_text(doc, 2)
    assert "60 days" in _page_text(doc, 8)
    assert max(b.page for b in doc.blocks if b.page is not None) == 8


def test_AC_2_2_02_scanned_notice_raises_no_text_layer() -> None:
    with pytest.raises(NoTextLayerError) as ei:
        parse_pdf((SEED / "Scanned_Notice.pdf").read_bytes())
    assert ei.value.code == "no_text_layer"
    assert ei.value.message == NO_TEXT_MSG
    assert ei.value.details == {}
    assert not isinstance(ei.value, UnreadableDocumentError)


@pytest.mark.parametrize(
    ("path", "pages"),
    [
        (SEED / "HR_Leave_Policy_v1.pdf", 8),
        (SEED / "HR_Leave_Policy_v2.pdf", 9),
        (SEED / "Travel_and_Expense.pdf", 11),
        (SEED / "Code_of_Conduct.pdf", 12),
        (EVAL_UPLOADS / "Project_Brief_Alpha.pdf", 4),
        (EVAL_UPLOADS / "Long_Report.pdf", 79),
    ],
)
def test_FR_2_2_02_corpus_pdfs_cover_their_physical_pages(path: Path, pages: int) -> None:
    doc = parse_pdf(path.read_bytes())
    assert doc.parser == "pypdf"
    numbers = [b.page for b in doc.blocks]
    assert all(p is not None and 1 <= p <= pages for p in numbers)
    assert numbers == sorted(numbers)  # type: ignore[type-var]
    assert max(numbers) == pages  # type: ignore[type-var]
    section: str | None = None
    seen_heading = False
    for b in doc.blocks:
        assert b.kind in ("heading", "paragraph")
        assert b.text
        assert b.text == clean_line(b.text)
        if b.kind == "heading":
            seen_heading = True
            section = b.text
        elif seen_heading:
            assert b.section is not None
            assert b.section == section
    assert seen_heading


def test_FR_2_2_02_synthetic_pages_get_physical_numbers_in_order() -> None:
    doc = parse_pdf(_make_pdf([["alpha text one"], ["beta text two"], ["gamma text three"]]))
    assert [(b.page, b.text, b.kind, b.section) for b in doc.blocks] == [
        (1, "alpha text one", "paragraph", None),
        (2, "beta text two", "paragraph", None),
        (3, "gamma text three", "paragraph", None),
    ]


def test_FR_2_2_02_headings_start_sections() -> None:
    lines = [
        "HR LEAVE POLICY",
        "Intro line one",
        "intro line two",
        "1. Purpose",
        "This policy applies to all staff",
        "1.1 Scope",
        "Contractors are covered too",
    ]
    doc = parse_pdf(_make_pdf([lines]))
    assert [(b.kind, b.section, b.text) for b in doc.blocks] == [
        ("heading", "HR LEAVE POLICY", "HR LEAVE POLICY"),
        ("paragraph", "HR LEAVE POLICY", "Intro line one intro line two"),
        ("heading", "1. Purpose", "1. Purpose"),
        ("paragraph", "1. Purpose", "This policy applies to all staff"),
        ("heading", "1.1 Scope", "1.1 Scope"),
        ("paragraph", "1.1 Scope", "Contractors are covered too"),
    ]
    variant = parse_pdf(_make_pdf([["Some intro words here", "1. Purpose", "Body text of it"]]))
    assert variant.blocks[0].kind == "paragraph"
    assert variant.blocks[0].section is None


def test_FR_2_2_02_chapter_headings_start_sections() -> None:
    doc = parse_pdf(
        _make_pdf(
            [
                ["Chapter 1: Pune hub", "Throughput rose in the first quarter"],
                ["Volumes held steady through the monsoon"],
                ["Chapter 2: Nagpur hub", "Nagpur added two loading bays"],
            ]
        )
    )
    assert [(b.page, b.kind, b.section, b.text) for b in doc.blocks] == [
        (1, "heading", "Chapter 1: Pune hub", "Chapter 1: Pune hub"),
        (1, "paragraph", "Chapter 1: Pune hub", "Throughput rose in the first quarter"),
        (2, "paragraph", "Chapter 1: Pune hub", "Volumes held steady through the monsoon"),
        (3, "heading", "Chapter 2: Nagpur hub", "Chapter 2: Nagpur hub"),
        (3, "paragraph", "Chapter 2: Nagpur hub", "Nagpur added two loading bays"),
    ]
    long_doc = parse_pdf((EVAL_UPLOADS / "Long_Report.pdf").read_bytes())
    headings = [b.text for b in long_doc.blocks if b.kind == "heading"]
    chapters = {h for h in headings if re.match(r"^Chapter \d+:", h)}
    assert len(chapters) == 20
    first = next(h for h in headings if h.startswith("Chapter "))
    assert first == "Chapter 1: Pune hub"
    assert "Annual Operations Report" not in headings
    assert not any(h.startswith("Page ") for h in headings)


def test_FR_2_2_02_section_carries_over_pages_and_paragraphs_split_at_page_end() -> None:
    doc = parse_pdf(
        _make_pdf([["2. Annual leave", "Annual leave is 22 days"], ["per year for employees"]])
    )
    assert [(b.page, b.kind, b.section, b.text) for b in doc.blocks] == [
        (1, "heading", "2. Annual leave", "2. Annual leave"),
        (1, "paragraph", "2. Annual leave", "Annual leave is 22 days"),
        (2, "paragraph", "2. Annual leave", "per year for employees"),
    ]


def test_FR_2_2_02_lines_joined_and_figure_lines_are_not_headings() -> None:
    doc = parse_pdf(
        _make_pdf(
            [
                [
                    "1. Casual leave",
                    "Employees get",
                    "14 days of casual   leave per year",
                    "and contractors get 6 days.",
                ]
            ]
        )
    )
    assert [b.kind for b in doc.blocks] == ["heading", "paragraph"]
    assert doc.blocks[1].text == (
        "Employees get 14 days of casual leave per year and contractors get 6 days."
    )


def test_edge_mixed_text_and_image_pages_accepted_with_physical_pages() -> None:
    doc = parse_pdf(
        _make_pdf(
            [
                ["3. Sick leave", "Employees get 10 days of paid sick leave"],
                [],
                ["Contractors get up to 5 days unpaid"],
            ]
        )
    )
    assert all(b.page != 2 for b in doc.blocks)
    last = doc.blocks[-1]
    assert last.page == 3
    assert last.section == "3. Sick leave"


@pytest.mark.parametrize(
    "pages",
    [
        [[]],
        [[], [], []],
        [["Page 1"]],
        [["     "]],
        [[], ["Page 2 of 2"]],
    ],
)
def test_FR_2_2_03_near_empty_text_raises_no_text_layer(pages: list[list[str]]) -> None:
    with pytest.raises(NoTextLayerError) as ei:
        parse_pdf(_make_pdf(pages))
    assert ei.value.code == "no_text_layer"


def test_FR_2_2_03_threshold_boundary() -> None:
    assert MIN_TEXT_CHARS == 20
    doc = parse_pdf(_make_pdf([["abcde fghij klmno pqrst"]]))
    assert len(doc.blocks) == 1
    assert doc.blocks[0].kind == "paragraph"
    with pytest.raises(NoTextLayerError):
        parse_pdf(_make_pdf([["abcde fghij klmno pqrs"]]))


def test_FR_2_2_02_control_characters_are_cleaned() -> None:
    doc = parse_pdf(_make_pdf([["Leave\tpolicy text here ok"]]))
    assert doc.blocks[0].text == "Leave policy text here ok"
    assert clean_line("a\x00b\x0bc  d ") == "a b c d"


@pytest.mark.parametrize("data", CORRUPT_CASES)
def test_edge_corrupt_pdf_raises_unreadable(data: bytes) -> None:
    with pytest.raises(UnreadableDocumentError) as ei:
        parse_pdf(data)
    exc = ei.value
    assert exc.code == "unprocessable"
    assert exc.message == UNREADABLE_MSG
    cause = exc.details["cause"]
    assert set(exc.details) == {"cause"}
    assert isinstance(cause, str) and cause
    if data == CORRUPT_CASES[2].values[0]:
        assert cause == "no_pages"
    assert exc.__cause__ is None and exc.__context__ is None


def test_edge_password_protected_pdf_raises_unreadable() -> None:
    data = _encrypt(_make_pdf([["Secret leave policy text line"]]), user="secret", owner="owner")
    with pytest.raises(UnreadableDocumentError) as ei:
        parse_pdf(data)
    assert ei.value.message == UNREADABLE_MSG
    assert ei.value.details == {"cause": "FileNotDecryptedError"}


def test_owner_password_only_pdf_parses() -> None:
    data = _encrypt(_make_pdf([["Open leave policy text line"]]), user="", owner="owner")
    doc = parse_pdf(data)
    assert [(b.page, b.text) for b in doc.blocks] == [(1, "Open leave policy text line")]


@pytest.mark.parametrize(
    "cut",
    [1000, len(LEAVE_V2) // 4, len(LEAVE_V2) // 2, 3 * len(LEAVE_V2) // 4, len(LEAVE_V2) - 10],
)
def test_edge_truncated_pdf_raises_only_typed_errors(cut: int) -> None:
    try:
        result = parse_pdf(LEAVE_V2[:cut])
    except (UnreadableDocumentError, NoTextLayerError):
        return
    assert isinstance(result, ParsedDocument)


def test_NFR_2_2_03_parse_is_deterministic() -> None:
    a = parse_pdf(LEAVE_V2)
    b = parse_pdf(bytes(bytearray(LEAVE_V2)))
    assert a == b
    assert a.model_dump_json() == b.model_dump_json()


def test_NFR_2_2_02_parsing_logs_no_document_text(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="pypdf")
    logging.getLogger("pypdf").propagate = True  # restored by the _restore_logging fixture
    secret = _encrypt(_make_pdf([["Secret leave policy text line"]]), user="s", owner="o")
    parse_pdf(LEAVE_V2)
    errors: list[AppError] = []
    for data in ((SEED / "Scanned_Notice.pdf").read_bytes(), b"%PDF-1.7\n\xff\xfe garbage", secret):
        with pytest.raises(AppError) as ei:
            parse_pdf(data)
        errors.append(ei.value)
    needles = ("casual leave", "orbithr", "secret leave policy")
    for rec in caplog.records:
        blob = (rec.getMessage() + " " + repr(rec.__dict__)).lower()
        assert not any(n in blob for n in needles)
    for exc in errors:
        blob = (str(exc) + exc.message + repr(exc.details) + repr(exc.args)).lower()
        assert "secret leave policy" not in blob


def test_NFR_2_2_02_malformed_content_stream_text_never_reaches_app_log() -> None:
    bad = _make_pdf([["Secret leave policy text line here"]]).replace(
        b"Tj 0 -14 Td", b"Tj <</Secret leave policy text>> BI ID", 1
    )
    root = logging.getLogger()
    pypdf_logger = logging.getLogger("pypdf")
    saved = (list(root.handlers), root.level, pypdf_logger.level, pypdf_logger.propagate)
    stream = io.StringIO()
    try:
        configure_logging("DEBUG", stream)
        try:
            parse_pdf(bad)
        except AppError:
            pass
        output = stream.getvalue().lower()
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])
        pypdf_logger.setLevel(saved[2])
        pypdf_logger.propagate = saved[3]
    assert "secret leave policy" not in output


def test_NFR_2_2_01_twenty_page_pdf_parses_quickly() -> None:
    pages = []
    for p in range(20):
        lines = []
        for i in range(40):
            if i % 10 == 0:
                lines.append(f"{p * 4 + i // 10 + 1}. Section heading")
            else:
                lines.append(f"Sentence {i} on page {p} describing the leave rules in detail ok")
        pages.append(lines)
    data = _make_pdf(pages)
    start = time.perf_counter()
    doc = parse_pdf(data)
    assert time.perf_counter() - start < 6.0
    assert len({b.page for b in doc.blocks}) == 20


def test_parsed_document_json_shape_matches_backend_schema_5() -> None:
    dump = parse_pdf(LEAVE_V2).model_dump(mode="json")
    assert set(dump) == {"parser", "blocks"}
    assert dump["parser"] == "pypdf"
    for block in dump["blocks"]:
        assert set(block) == {"page", "section", "kind", "text"}
        assert isinstance(block["page"], int)


def test_no_text_layer_and_unreadable_error_classes() -> None:
    a, b = NoTextLayerError(), UnreadableDocumentError()
    for exc, code, msg in ((a, "no_text_layer", NO_TEXT_MSG), (b, "unprocessable", UNREADABLE_MSG)):
        assert isinstance(exc, UnprocessableError)
        assert isinstance(exc, AppError)
        assert exc.status_code == 422
        assert exc.code == code
        assert exc.message == msg
        assert exc.commit_on_error is False
        assert exc.details == {}


def test_parser_modules_layering() -> None:
    banned = (
        "logging",
        "sqlalchemy",
        "pinecone",
        "app.providers",
        "app.repositories",
        "app.services",
        "app.core.config",
    )
    for name in ("pdf_parser.py", "headings.py", "parsed_document.py"):
        tree = ast.parse((ROOT / "app" / "ingestion" / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            mods: list[str] = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            for mod in mods:
                assert not any(mod == b or mod.startswith(b + ".") for b in banned), (name, mod)


def test_helper_make_pdf_is_readable_by_pypdf() -> None:
    reader = PdfReader(io.BytesIO(_make_pdf([["Line one here", "Line two here"], []])))
    assert len(reader.pages) == 2
    lines = [clean_line(x) for x in reader.pages[0].extract_text().splitlines() if x.strip()]
    assert lines == ["Line one here", "Line two here"]
    assert (reader.pages[1].extract_text() or "") == ""
