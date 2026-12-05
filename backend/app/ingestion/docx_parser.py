"""DOCX parser: python-docx in document order; Heading styles become sections, page is null."""

import io
import re
import zipfile
from typing import Final

import docx
from docx.enum.style import WD_STYLE_TYPE
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph

from app.core.errors import EMPTY_DOCUMENT_MESSAGE, UnreadableDocumentError
from app.ingestion.headings import clean_line
from app.ingestion.parsed_document import Block, BlockKind, ParsedDocument

PARSER_NAME: Final = "python-docx"
MAX_UNCOMPRESSED_BYTES: Final = 100 * 1024 * 1024  # sum of declared member sizes
MAX_PART_BYTES: Final = 25 * 1024 * 1024  # declared size of any single member, whatever its name
MAX_BLOCKS: Final = 20_000  # far above any real policy or contract
MAX_BODY_ELEMENTS: Final = 50_000  # every body child, empty paragraphs included
MAX_STYLES: Final = 5_000  # real documents have a few hundred
ROW_SEPARATOR: Final = " | "
_HEADING_STYLE = re.compile(r"^heading [1-9]$", re.IGNORECASE)

_RUN_XPATH: Final = (
    ".//w:r[not(ancestor::w:r) and not(ancestor::w:del) and not(ancestor::w:moveFrom)]"
)

_Item = tuple[BlockKind, str]


def parse_docx(data: bytes) -> ParsedDocument:
    items = _extract_items(data)
    if not items:
        raise UnreadableDocumentError(EMPTY_DOCUMENT_MESSAGE, details={"cause": "no_text"})
    return ParsedDocument(parser=PARSER_NAME, blocks=_build_blocks(items))


def _extract_items(data: bytes) -> list[_Item]:
    cause: str | None = None
    items: list[_Item] = []
    try:
        _check_package(data)
        items = _read_items(data)
    except _TooLarge as exc:
        cause = exc.cause
    except Exception as exc:  # noqa: BLE001  # python-docx/zipfile/lxml raise many types
        cause = type(exc).__name__
    if cause is not None:
        # raised outside the except block so no exception chain (and no document text) rides along
        raise UnreadableDocumentError(details={"cause": cause})
    return items


class _TooLarge(Exception):
    def __init__(self, cause: str) -> None:
        super().__init__(cause)
        self.cause = cause


def _check_package(data: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        infos = zf.infolist()
        if sum(info.file_size for info in infos) > MAX_UNCOMPRESSED_BYTES:
            raise _TooLarge("uncompressed_too_large")
        if any(info.file_size > MAX_PART_BYTES for info in infos):
            raise _TooLarge("uncompressed_too_large")


def _read_items(data: bytes) -> list[_Item]:
    document = docx.Document(io.BytesIO(data))
    if len(document.element.body) > MAX_BODY_ELEMENTS:
        raise _TooLarge("too_many_blocks")
    if len(document.styles.element.style_lst) > MAX_STYLES:
        raise _TooLarge("too_many_styles")
    # resolve styles once per document: a per-paragraph `paragraph.style` lookup is far too slow
    known_ids: set[str] = set()
    heading_ids: set[str] = set()
    for style in document.styles:
        if style.style_id:
            known_ids.add(style.style_id)
        if (
            style.type == WD_STYLE_TYPE.PARAGRAPH
            and style.name
            and _HEADING_STYLE.match(style.name)
        ):
            heading_ids.add(style.style_id)
    default = document.styles.default(WD_STYLE_TYPE.PARAGRAPH)
    default_is_heading = default is not None and default.style_id in heading_ids
    items: list[_Item] = []
    for element in document.iter_inner_content():
        if isinstance(element, Paragraph):
            text = _paragraph_text(element)
            if text:
                sid = element._p.style  # raw w:pStyle value, None when absent
                if sid is None or sid not in known_ids:  # python-docx falls back to the default
                    is_heading = default_is_heading
                else:
                    is_heading = sid in heading_ids
                items.append(("heading" if is_heading else "paragraph", text))
        else:
            items.extend(
                ("paragraph", row) for row in _table_rows(element, MAX_BLOCKS - len(items))
            )
        if len(items) > MAX_BLOCKS:
            raise _TooLarge("too_many_blocks")
    return items


def _paragraph_text(paragraph: Paragraph) -> str:
    # python-docx's Paragraph.text skips runs inside inline wrappers (w:ins, w:moveTo, w:smartTag,
    # w:sdt, w:fldSimple, w:customXml, nested); w:del/w:moveFrom are left out on purpose
    return clean_line("".join(r.text for r in paragraph._p.xpath(_RUN_XPATH)))


def _cell_text(cell: _Cell) -> str:
    return clean_line(" ".join(_paragraph_text(p) for p in cell.paragraphs))


def _table_rows(table: Table, budget: int) -> list[str]:
    if len(table._tbl.tr_lst) > budget:
        raise _TooLarge("too_many_blocks")
    rows: list[str] = []
    for row in table.rows:
        cells: list[str] = []
        previous: _Cell | None = None
        for cell in row.cells:
            if cell is previous:  # horizontal span: python-docx repeats the same object
                continue
            previous = cell
            text = _cell_text(cell)
            if text:
                cells.append(text)
        if cells:
            rows.append(ROW_SEPARATOR.join(cells))
    return rows


def _build_blocks(items: list[_Item]) -> list[Block]:
    section: str | None = None
    blocks: list[Block] = []
    for kind, text in items:
        if kind == "heading":
            section = text
        blocks.append(Block(page=None, section=section, kind=kind, text=text))
    return blocks
