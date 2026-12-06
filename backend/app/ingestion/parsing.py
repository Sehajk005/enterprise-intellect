"""Parser dispatcher: picks the parser from the stored, magic-byte-detected MIME type (spec 2.4.2).

Never keyed on the client's Content-Type or the filename. Pure and synchronous; the parsers' own
errors pass through unchanged.
"""

from collections.abc import Callable
from typing import Final

from app.core.errors import UnreadableDocumentError
from app.ingestion.docx_parser import parse_docx
from app.ingestion.file_validation import MIME_TYPES, FileKind
from app.ingestion.parsed_document import ParsedDocument
from app.ingestion.pdf_parser import parse_pdf
from app.ingestion.txt_parser import parse_txt

PARSERS: Final[dict[str, Callable[[bytes], ParsedDocument]]] = {
    MIME_TYPES[FileKind.PDF]: parse_pdf,
    MIME_TYPES[FileKind.DOCX]: parse_docx,
    MIME_TYPES[FileKind.TXT]: parse_txt,
}


def parse_document(mime_type: str, data: bytes) -> ParsedDocument:
    parser = PARSERS.get(mime_type)
    if parser is None:
        raise UnreadableDocumentError(details={"cause": "unknown_mime_type"})
    return parser(data)
