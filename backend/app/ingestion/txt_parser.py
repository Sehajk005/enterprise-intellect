"""TXT parser: UTF-8 text split on blank lines; heading-like lines start sections; page is null."""

import io
import re
import unicodedata
from collections.abc import Iterator
from typing import Final

from app.core.errors import EMPTY_DOCUMENT_MESSAGE, UnreadableDocumentError
from app.ingestion.headings import clean_line, is_heading_line
from app.ingestion.parsed_document import Block, ParsedDocument

PARSER_NAME: Final = "txt"
MAX_BLOCKS: Final = 20_000  # same cap as the DOCX parser


def parse_txt(data: bytes) -> ParsedDocument:
    text = _decode(data)
    blocks = _build_blocks(text)
    if not blocks:
        raise UnreadableDocumentError(EMPTY_DOCUMENT_MESSAGE, details={"cause": "no_text"})
    return ParsedDocument(parser=PARSER_NAME, blocks=blocks)


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")  # strict; strips one leading BOM
    except UnicodeDecodeError:
        pass
    # raised outside the except block so no chained error (it quotes input bytes) rides along
    raise UnreadableDocumentError(details={"cause": "not_utf8"})


_BREAK = re.compile(r"\r\n|[\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")  # as str.splitlines


def _lines(text: str) -> Iterator[str]:
    """Yield lines lazily so no list of every line is built (memory stays O(input))."""
    start = 0
    for m in _BREAK.finditer(text):
        yield text[start : m.start()]
        start = m.end()
    if start < len(text):
        yield text[start:]


def _build_blocks(text: str) -> list[Block]:
    blocks: list[Block] = []
    buffer = io.StringIO()
    section: str | None = None
    for raw in _lines(text):
        line = _visible(raw)
        if not line:
            _flush(blocks, buffer, section)
        elif is_heading_line(line):
            _flush(blocks, buffer, section)
            section = line
            blocks.append(Block(page=None, section=line, kind="heading", text=line))
        else:
            if buffer.tell():
                buffer.write(" ")
            buffer.write(line)
        _ensure_within_cap(blocks)
    _flush(blocks, buffer, section)
    _ensure_within_cap(blocks)
    return blocks


def _visible(line: str) -> str:
    # drop zero-width / BOM format chars (Cf) that clean_line keeps, then re-clean
    return clean_line("".join(c for c in line if unicodedata.category(c) != "Cf"))


def _ensure_within_cap(blocks: list[Block]) -> None:
    if len(blocks) > MAX_BLOCKS:
        raise UnreadableDocumentError(details={"cause": "too_many_blocks"})


def _flush(blocks: list[Block], buffer: io.StringIO, section: str | None) -> None:
    if buffer.tell():
        blocks.append(Block(page=None, section=section, kind="paragraph", text=buffer.getvalue()))
        buffer.seek(0)
        buffer.truncate()
