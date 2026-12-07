"""PDF parser: pypdf page by page into blocks with physical page numbers."""

import io
from typing import Final

from pypdf import PdfReader

from app.core.errors import NoTextLayerError, UnreadableDocumentError
from app.ingestion.headings import clean_line, is_heading_line
from app.ingestion.parsed_document import Block, ParsedDocument

PARSER_NAME: Final = "pypdf"
MIN_TEXT_CHARS: Final = 20  # non-whitespace characters across the whole document


def parse_pdf(data: bytes) -> ParsedDocument:
    page_texts = _extract_pages(data)
    total = sum(len("".join(clean_line(t).split())) for t in page_texts)
    if total < MIN_TEXT_CHARS:
        raise NoTextLayerError()
    return ParsedDocument(parser=PARSER_NAME, blocks=_build_blocks(page_texts))


def _extract_pages(data: bytes) -> list[str]:
    cause: str | None = None
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = list(reader.pages)
        texts = [page.extract_text() or "" for page in pages]
    except Exception as exc:  # noqa: BLE001  # pypdf raises many types on bad input
        cause = type(exc).__name__
    if cause is not None:
        # raised outside the except block so no exception chain (and no PDF text) rides along
        raise UnreadableDocumentError(details={"cause": cause})
    if not pages:
        raise UnreadableDocumentError(details={"cause": "no_pages"})
    return texts


def _flush(blocks: list[Block], buffer: list[str], page: int, section: str | None) -> None:
    if buffer:
        blocks.append(Block(page=page, section=section, kind="paragraph", text=" ".join(buffer)))
        buffer.clear()


def _build_blocks(page_texts: list[str]) -> list[Block]:
    blocks: list[Block] = []
    section: str | None = None
    for page_no, text in enumerate(page_texts, start=1):
        buffer: list[str] = []
        for raw in text.splitlines():
            line = clean_line(raw)
            if not line:
                _flush(blocks, buffer, page_no, section)
            elif is_heading_line(line):
                _flush(blocks, buffer, page_no, section)
                section = line
                blocks.append(Block(page=page_no, section=line, kind="heading", text=line))
            else:
                buffer.append(line)
        _flush(blocks, buffer, page_no, section)
    return blocks
