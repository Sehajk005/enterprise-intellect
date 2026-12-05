"""Unit tests for the DOCX parser (spec 2.2.3)."""

import ast
import io
import logging
import random
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import docx
import pytest
from docx.document import Document as DocxDocument

from app.core.errors import (
    EMPTY_DOCUMENT_MESSAGE,
    UNREADABLE_DOCUMENT_MESSAGE,
    NoTextLayerError,
    UnreadableDocumentError,
)
from app.ingestion import docx_parser
from app.ingestion.docx_parser import MAX_UNCOMPRESSED_BYTES, parse_docx
from app.ingestion.headings import clean_line
from app.ingestion.parsed_document import ParsedDocument

BACKEND = Path(__file__).resolve().parents[2]
SEED = BACKEND / "seed_docs"
EVAL_UPLOADS = BACKEND / "eval" / "uploads"
IT_PATH = SEED / "IT_Acceptable_Use.docx"
VENDOR_PATH = EVAL_UPLOADS / "Vendor_Contract_Beta.docx"

# Corpus pins, from a one-off python-docx inspection of the committed file.
IT_HEADINGS: tuple[str, ...] = (
    "1. Purpose and scope",
    "2. Accounts and passwords",
    "3. Devices and software",
    "4. Networks and data",
    "5. Allowed and prohibited actions",
    "Allowed",
    "Prohibited",
    "6. Incidents and enforcement",
)
IT_SECTIONS: tuple[str, ...] = (
    "1. Purpose and scope",
    "2. Accounts and passwords",
    "3. Devices and software",
    "4. Networks and data",
    "5. Allowed and prohibited actions",
    "6. Incidents and enforcement",
)
IT_TABLE_ROW: tuple[str, ...] | None = None  # the IT file has no table (Q1)


def _make_docx(build: Callable[[DocxDocument], None]) -> bytes:
    document = docx.Document()
    build(document)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _texts(doc: ParsedDocument) -> list[tuple[str, str | None, str]]:
    return [(b.kind, b.section, b.text) for b in doc.blocks]


def _it_bytes() -> bytes:
    return IT_PATH.read_bytes()


def _is_subsequence(small: tuple[str, ...], big: tuple[str, ...]) -> bool:
    it = iter(big)
    return all(item in it for item in small)


def _fill_table(table: Any, rows: list[list[str]]) -> None:
    for r, values in enumerate(rows):
        for c, value in enumerate(values):
            table.cell(r, c).text = value


def _table(document: DocxDocument, rows: list[list[str]]) -> Any:
    table = document.add_table(rows=len(rows), cols=len(rows[0]))
    _fill_table(table, rows)
    return table


# 1
def test_AC_2_2_03_it_policy_sections_match_headings() -> None:
    doc = parse_docx(_it_bytes())
    assert doc.parser == "python-docx"
    assert tuple(b.text for b in doc.blocks if b.kind == "heading") == IT_HEADINGS
    assert len(IT_SECTIONS) == 6
    assert _is_subsequence(IT_SECTIONS, IT_HEADINGS)
    for b in doc.blocks:
        if b.kind == "heading":
            assert b.section == b.text
        assert b.page is None


# 2
@pytest.mark.parametrize(
    ("anchor", "number"),
    [
        ("14 characters", 2),
        ("180 days", 2),
        ("5 minutes", 3),
        ("Software Center", 3),
        ("Orbitra-Guest", 4),
        ("30 minutes", 5),
        ("USB", 5),
        ("2 hours", 6),
        ("security@orbitra.example", 6),
    ],
)
def test_AC_2_2_03_it_policy_facts_sit_in_their_numbered_section(anchor: str, number: int) -> None:
    doc = parse_docx(_it_bytes())
    hit = next(
        (b for b in doc.blocks if b.kind != "heading" and anchor.lower() in b.text.lower()),
        None,
    )
    assert hit is not None, f"anchor {anchor!r} not found in any parsed block"
    start = IT_HEADINGS.index(IT_SECTIONS[number - 1])
    end = IT_HEADINGS.index(IT_SECTIONS[number]) if number < len(IT_SECTIONS) else len(IT_HEADINGS)
    assert hit.section in IT_HEADINGS[start:end]


# 3
def test_AC_2_2_03_table_row_cells_come_out_in_order() -> None:
    def build(d: DocxDocument) -> None:
        d.add_heading("Device rules", 1)
        _table(
            d,
            [
                ["Device", "Allowed", "Prohibited"],
                ["Laptop", "Software Center apps", "Personal USB drives"],
            ],
        )
        d.add_paragraph("Report breaches within 2 hours")

    doc = parse_docx(_make_docx(build))
    assert _texts(doc) == [
        ("heading", "Device rules", "Device rules"),
        ("paragraph", "Device rules", "Device | Allowed | Prohibited"),
        ("paragraph", "Device rules", "Laptop | Software Center apps | Personal USB drives"),
        ("paragraph", "Device rules", "Report breaches within 2 hours"),
    ]
    assert all(b.page is None for b in doc.blocks)


# 4
def test_AC_2_2_03_it_policy_table_row_in_order() -> None:
    if IT_TABLE_ROW is not None:
        doc = parse_docx(_it_bytes())
        match = [b for b in doc.blocks if b.text == " | ".join(IT_TABLE_ROW)]
        assert match
        assert match[0].kind == "paragraph"
        assert match[0].section in IT_HEADINGS
    else:
        assert docx.Document(str(IT_PATH)).tables == []


# 5
def test_FR_2_2_04_heading_styles_start_flat_sections() -> None:
    def build(d: DocxDocument) -> None:
        d.add_heading("Passwords", 1)
        d.add_paragraph("Use 14 characters")
        d.add_heading("Rotation", 2)
        d.add_paragraph("Change every 180 days")
        d.add_heading("Exceptions", 3)
        d.add_paragraph("None allowed")
        d.add_heading("Devices", 1)
        d.add_paragraph("Lock after 5 minutes")

    doc = parse_docx(_make_docx(build))
    assert sum(b.kind == "heading" for b in doc.blocks) == 4
    paragraphs = [b for b in doc.blocks if b.kind == "paragraph"]
    assert [b.section for b in paragraphs] == ["Passwords", "Rotation", "Exceptions", "Devices"]


# 6
def test_FR_2_2_04_non_heading_styles_are_paragraphs() -> None:
    def build(d: DocxDocument) -> None:
        d.add_paragraph("Opening note")
        d.add_heading("IT Acceptable Use", 0)
        d.add_paragraph("ALLOWED USES")
        d.add_paragraph("1. Purpose")
        d.add_paragraph("Personal USB drives", style="List Bullet")
        d.add_heading("Scope", 1)
        d.add_paragraph("Applies to all staff")

    doc = parse_docx(_make_docx(build))
    first = doc.blocks[:4]
    assert all(b.kind == "paragraph" and b.section is None for b in first)
    assert doc.blocks[4].kind == "paragraph" and doc.blocks[4].section is None
    assert [b.text for b in doc.blocks if b.kind == "heading"] == ["Scope"]
    assert doc.blocks[-1].section == "Scope"


# 7
def test_FR_2_2_04_paragraphs_and_tables_keep_document_order() -> None:
    def build(d: DocxDocument) -> None:
        d.add_paragraph("Intro text")
        _table(d, [["a1", "b1"]])
        d.add_paragraph("Middle text")
        d.add_heading("Two", 1)
        _table(d, [["a2", "b2"]])

    doc = parse_docx(_make_docx(build))
    assert [b.text for b in doc.blocks] == [
        "Intro text",
        "a1 | b1",
        "Middle text",
        "Two",
        "a2 | b2",
    ]
    assert [b.section for b in doc.blocks] == [None, None, None, "Two", "Two"]


# 8
def test_FR_2_2_04_table_flattening_rules() -> None:
    def build(d: DocxDocument) -> None:
        d.add_heading("T", 1)
        # (a) plain 3x3
        _table(d, [["r1a", "r1b", "r1c"], ["r2a", "r2b", "r2c"], ["r3a", "r3b", "r3c"]])
        # (b) + (c)
        _table(d, [["x", "", "z"], ["", "", ""]])
        # (d) two paragraphs in a cell
        t = _table(d, [["", "tail"]])
        t.cell(0, 0).text = "line one"
        t.cell(0, 0).add_paragraph("line two")
        # (e) horizontal merge
        t = _table(d, [["", "", "c"]])
        merged = t.cell(0, 0).merge(t.cell(0, 1))
        merged.text = "merged"
        # (f) vertical merge
        t = _table(d, [["", "Lock 5 min"], ["", "Software Center only"]])
        v = t.cell(0, 0).merge(t.cell(1, 0))
        v.text = "Laptops"

    doc = parse_docx(_make_docx(build))
    rows = [b.text for b in doc.blocks if b.kind == "paragraph"]
    assert rows == [
        "r1a | r1b | r1c",
        "r2a | r2b | r2c",
        "r3a | r3b | r3c",
        "x | z",
        "line one line two | tail",
        "merged | c",
        "Laptops | Lock 5 min",
        "Laptops | Software Center only",
    ]
    assert all(b.section == "T" for b in doc.blocks)


# 9
def test_FR_2_2_04_text_is_cleaned_and_blank_paragraphs_skipped() -> None:
    def build(d: DocxDocument) -> None:
        d.add_paragraph("Leave\tpolicy\ntext   here")
        d.add_paragraph("   ")
        d.add_paragraph("")
        d.add_heading("Real", 1)
        d.add_heading("", 1)
        d.add_paragraph("after")

    doc = parse_docx(_make_docx(build))
    assert _texts(doc) == [
        ("paragraph", None, "Leave policy text here"),
        ("heading", "Real", "Real"),
        ("paragraph", "Real", "after"),
    ]
    assert all(b.text == clean_line(b.text) for b in doc.blocks)


# 10
def test_FR_2_2_04_page_is_null_even_with_page_breaks() -> None:
    def build(d: DocxDocument) -> None:
        d.add_heading("One", 1)
        d.add_paragraph("first body")
        d.add_page_break()
        d.add_heading("Two", 1)
        d.add_paragraph("second body")

    doc = parse_docx(_make_docx(build))
    assert all(b.page is None for b in doc.blocks)
    dump = doc.model_dump(mode="json")
    assert all(b["page"] is None for b in dump["blocks"])
    assert [b.text for b in doc.blocks if b.kind == "heading"] == ["One", "Two"]
    assert {b.section for b in doc.blocks} == {"One", "Two"}


# 11
def test_FR_2_2_04_long_heading_is_still_a_heading() -> None:
    long_text = "H" * 120

    def build(d: DocxDocument) -> None:
        d.add_heading(long_text, 2)
        d.add_paragraph("body text")

    doc = parse_docx(_make_docx(build))
    assert doc.blocks[0].kind == "heading"
    assert doc.blocks[0].text == long_text
    assert doc.blocks[1].section == long_text


# 12
@pytest.mark.parametrize(("path", "min_headings"), [(IT_PATH, 6), (VENDOR_PATH, 5)])
def test_FR_2_2_04_corpus_docx_invariants(path: Path, min_headings: int) -> None:
    doc = parse_docx(path.read_bytes())
    assert doc.parser == "python-docx"
    assert sum(b.kind == "heading" for b in doc.blocks) >= min_headings
    current: str | None = None
    for b in doc.blocks:
        assert b.page is None
        assert b.kind in {"heading", "paragraph"}
        assert b.text
        assert b.text == clean_line(b.text)
        if b.kind == "heading":
            current = b.text
        assert b.section == current


# 13
def _empty_doc(d: DocxDocument) -> None:
    pass


def _blank_doc(d: DocxDocument) -> None:
    d.add_paragraph("   ")
    d.add_paragraph("")
    _table(d, [["", ""], ["", ""]])


def _empty_heading_doc(d: DocxDocument) -> None:
    d.add_heading("", 1)


@pytest.mark.parametrize("build", [_empty_doc, _blank_doc, _empty_heading_doc])
def test_behaviour_3_docx_without_text_raises_unreadable(
    build: Callable[[DocxDocument], None],
) -> None:
    with pytest.raises(UnreadableDocumentError) as info:
        parse_docx(_make_docx(build))
    assert not isinstance(info.value, NoTextLayerError)
    assert info.value.code == "unprocessable"
    assert info.value.message == "This document failed to process. It has no readable text."
    assert info.value.details == {"cause": "no_text"}


# 14
def test_docx_with_only_a_heading_parses() -> None:
    def build(d: DocxDocument) -> None:
        d.add_heading("Scope", 1)

    doc = parse_docx(_make_docx(build))
    assert _texts(doc) == [("heading", "Scope", "Scope")]


# 15
def _zip_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


CORRUPT_CASES: dict[str, bytes] = {
    "empty": b"",
    "pk_garbage": b"PK\x03\x04" + b"\xff" * 200,
    "zip_readme": _zip_bytes({"readme.txt": "hello"}),
    "xlsx_like": _zip_bytes(
        {
            "[Content_Types].xml": (
                '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                "</Types>"
            ),
        }
    ),
    "ole": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512,
    "random": random.Random(1234).randbytes(300),
}


@pytest.mark.parametrize("name", list(CORRUPT_CASES))
def test_edge_corrupt_or_encrypted_docx_raises_unreadable(name: str) -> None:
    with pytest.raises(UnreadableDocumentError) as info:
        parse_docx(CORRUPT_CASES[name])
    exc = info.value
    assert exc.code == "unprocessable"
    assert exc.message == UNREADABLE_DOCUMENT_MESSAGE
    cause = exc.details["cause"]
    assert isinstance(cause, str) and cause
    assert list(exc.details) == ["cause"]
    assert exc.__cause__ is None
    assert exc.__context__ is None


# 16
@pytest.mark.parametrize("cut", ["1000", "25", "50", "75", "minus10"])
def test_edge_truncated_docx_raises_only_typed_errors(cut: str) -> None:
    data = _it_bytes()
    n = {
        "1000": 1000,
        "25": len(data) // 4,
        "50": len(data) // 2,
        "75": len(data) * 3 // 4,
        "minus10": len(data) - 10,
    }[cut]
    try:
        result = parse_docx(data[:n])
    except UnreadableDocumentError:
        return
    assert isinstance(result, ParsedDocument)


# 17
def test_decompression_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    assert MAX_UNCOMPRESSED_BYTES == 100 * 1024 * 1024

    def build(d: DocxDocument) -> None:
        d.add_paragraph("one paragraph")

    data = _make_docx(build)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        total = sum(info.file_size for info in zf.infolist())
    monkeypatch.setattr(docx_parser, "MAX_UNCOMPRESSED_BYTES", total)
    assert parse_docx(data).blocks
    monkeypatch.setattr(docx_parser, "MAX_UNCOMPRESSED_BYTES", total - 1)
    with pytest.raises(UnreadableDocumentError) as info:
        parse_docx(data)
    assert info.value.details == {"cause": "uncompressed_too_large"}


# 18
def test_NFR_2_2_03_parse_is_deterministic() -> None:
    data = _it_bytes()
    first = parse_docx(data)
    second = parse_docx(bytes(bytearray(data)))
    assert first == second
    assert first.model_dump_json() == second.model_dump_json()


# 19
def test_NFR_2_2_02_parsing_logs_no_document_text(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="docx")

    def build_secret(d: DocxDocument) -> None:
        d.add_paragraph("Secret vendor clause text")

    secret = _make_docx(build_secret)
    caught: list[UnreadableDocumentError] = []

    parse_docx(_it_bytes())
    for data in (
        _make_docx(_empty_doc),
        CORRUPT_CASES["pk_garbage"],
        secret[: len(secret) * 6 // 10],
    ):
        try:
            parse_docx(data)
        except UnreadableDocumentError as err:
            caught.append(err)
    assert caught
    forbidden = ("Orbitra-Guest", "Software Center", "Secret vendor clause")
    for record in caplog.records:
        blob = record.getMessage() + " ".join(str(v) for v in record.__dict__.values())
        assert not any(word in blob for word in forbidden)
    for exc in caught:
        blob = f"{exc} {exc.message} {exc.details!r} {exc.args!r}"
        assert "Secret vendor clause" not in blob


# 20
def test_parsed_docx_json_shape_matches_backend_schema_5() -> None:
    doc = parse_docx(_it_bytes())
    dump = doc.model_dump(mode="json")
    assert set(dump) == {"parser", "blocks"}
    assert dump["parser"] == "python-docx"
    for block in dump["blocks"]:
        assert set(block) == {"page", "section", "kind", "text"}
        assert block["page"] is None
    assert ParsedDocument.model_validate(dump) == doc


# 21
def test_docx_parser_layering() -> None:
    tree = ast.parse(Path(docx_parser.__file__).read_text(encoding="utf-8"))
    forbidden = (
        "logging",
        "sqlalchemy",
        "pinecone",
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
            assert not any(name == f or name.startswith(f + ".") for f in forbidden), name


# 22
def test_empty_document_message_constant() -> None:
    assert EMPTY_DOCUMENT_MESSAGE == "This document failed to process. It has no readable text."
    assert EMPTY_DOCUMENT_MESSAGE.startswith("This document failed to process.")
    assert UnreadableDocumentError(EMPTY_DOCUMENT_MESSAGE).status_code == 422


# 23
def test_helper_make_docx_is_readable() -> None:
    def build(d: DocxDocument) -> None:
        d.add_heading("H", 1)
        d.add_paragraph("p")
        d.add_heading("T", 0)
        d.add_table(rows=1, cols=2)

    document = docx.Document(io.BytesIO(_make_docx(build)))
    assert [p.style.name for p in document.paragraphs if p.style] == [
        "Heading 1",
        "Normal",
        "Title",
    ]
    assert len(document.tables) == 1


def test_block_cap_stops_a_paragraph_flood() -> None:
    def build(d: DocxDocument) -> None:
        for _ in range(docx_parser.MAX_BLOCKS + 5):
            d.add_paragraph("a")

    with pytest.raises(UnreadableDocumentError) as info:
        parse_docx(_make_docx(build))
    assert info.value.details == {"cause": "too_many_blocks"}


def _one_paragraph(d: DocxDocument) -> None:
    d.add_paragraph("x")


def _rewrite_zip(data: bytes, rename: dict[str, str], edit: Callable[[str], str]) -> bytes:
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(data)) as src,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst,
    ):
        for info in src.infolist():
            content = src.read(info.filename)
            if info.filename == "word/document.xml":
                content = edit(content.decode("utf-8")).encode("utf-8")
            dst.writestr(rename.get(info.filename, info.filename), content)
    return out.getvalue()


def _body_rewrite(body_xml: str) -> Callable[[str], str]:
    def edit(xml: str) -> str:
        start = xml.index("<w:body>") + len("<w:body>")
        end = (
            xml.index("<w:sectPr", start) if "<w:sectPr" in xml[start:] else xml.index("</w:body>")
        )
        return xml[:start] + body_xml + xml[end:]

    return edit


def test_empty_paragraph_flood_is_capped() -> None:
    base = _make_docx(_one_paragraph)
    data = _rewrite_zip(base, {}, _body_rewrite("<w:p/>" * (docx_parser.MAX_BODY_ELEMENTS + 5)))
    with pytest.raises(UnreadableDocumentError) as info:
        parse_docx(data)
    assert info.value.details == {"cause": "too_many_blocks"}


def test_giant_table_is_capped_by_rows() -> None:
    row = "<w:tr><w:tc><w:p><w:r><w:t>a</w:t></w:r></w:p></w:tc></w:tr>"
    tbl = (
        "<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/></w:tblGrid>"
        + row * (docx_parser.MAX_BLOCKS + 5)
        + "</w:tbl>"
    )
    base = _make_docx(_one_paragraph)
    data = _rewrite_zip(base, {}, _body_rewrite(tbl))
    with pytest.raises(UnreadableDocumentError) as info:
        parse_docx(data)
    assert info.value.details == {"cause": "too_many_blocks"}


def test_part_size_cap_applies_to_any_member_name(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _make_docx(_one_paragraph)
    data = _rewrite_zip(base, {"word/document.xml": "word/main.xml"}, lambda x: x)
    monkeypatch.setattr(docx_parser, "MAX_PART_BYTES", 10)
    with pytest.raises(UnreadableDocumentError) as info:
        parse_docx(data)
    assert info.value.details == {"cause": "uncompressed_too_large"}


def test_inline_wrapped_runs_are_kept() -> None:
    from docx.oxml import parse_xml

    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    wrappers = [
        "<w:ins w:id='1' w:author='a'><w:r><w:t>Retention is 7 years</w:t></w:r></w:ins>",
        "<w:smartTag w:uri='u' w:element='e'><w:r><w:t>SmartTag text</w:t></w:r></w:smartTag>",
        "<w:sdt><w:sdtContent><w:r><w:t>Inline control text</w:t></w:r></w:sdtContent></w:sdt>",
        "<w:fldSimple w:instr='X'><w:r><w:t>Field text</w:t></w:r></w:fldSimple>",
        "<w:moveTo w:id='3' w:author='a'><w:r><w:t>Moved clause</w:t></w:r></w:moveTo>",
        "<w:customXml w:element='c'><w:r><w:t>CustomXml text</w:t></w:r></w:customXml>",
        "<w:hyperlink><w:ins w:id='4' w:author='a'><w:r><w:t>Inserted link</w:t></w:r></w:ins></w:hyperlink>",
        "<w:sdt><w:sdtContent><w:hyperlink><w:r><w:t>Link in control</w:t></w:r></w:hyperlink></w:sdtContent></w:sdt>",
        "<w:moveFrom w:id='5' w:author='a'><w:r><w:t>Moved away</w:t></w:r></w:moveFrom>",
        (
            "<w:del w:id='2' w:author='a'><w:r><w:delText>Gone</w:delText></w:r></w:del>"
            "<w:r><w:t>Visible</w:t></w:r>"
        ),
    ]

    def build(d: DocxDocument) -> None:
        for xml in wrappers:
            d.element.body.insert(0, parse_xml(f"<w:p {ns}>{xml}</w:p>"))

    texts = [b.text for b in parse_docx(_make_docx(build)).blocks]
    assert sorted(texts) == sorted(
        [
            "Retention is 7 years",
            "SmartTag text",
            "Inline control text",
            "Field text",
            "Visible",
            "Moved clause",
            "CustomXml text",
            "Inserted link",
            "Link in control",
        ]
    )
