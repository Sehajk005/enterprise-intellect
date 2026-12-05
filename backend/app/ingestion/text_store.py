"""Extracted text store: ParsedDocument <-> Backend Schema 5 JSON in FileStorage (ING-09)."""

from dataclasses import dataclass
from typing import Final

from app.core.errors import EMPTY_DOCUMENT_MESSAGE, UnreadableDocumentError
from app.ingestion.parsed_document import ParsedDocument
from app.providers.storage import FileStorage

TEXT_SEPARATOR: Final = "\n\n"  # between block texts when counting tokens
CHARS_PER_TOKEN: Final = 4  # same approximation as the 2.3.1 token count
_INVALID_CAUSE: Final = "invalid_extracted_text"


@dataclass(frozen=True, slots=True)
class ExtractedText:
    text_path: str  # storage key -> documents.text_path
    page_count: int | None  # -> documents.page_count
    token_count: int  # -> documents.token_count


def _invalid_text_error() -> UnreadableDocumentError:
    return UnreadableDocumentError(details={"cause": _INVALID_CAUSE})


def to_json_bytes(doc: ParsedDocument) -> bytes:
    return doc.model_dump_json().encode("utf-8")


def from_json_bytes(data: bytes) -> ParsedDocument:
    # Raised outside the except block so no pydantic error (which echoes input text) is chained.
    doc: ParsedDocument | None = None
    try:
        doc = ParsedDocument.model_validate_json(data, strict=True)
    except ValueError:  # bad JSON, bad UTF-8 or bad shape
        pass
    if doc is None:
        raise _invalid_text_error()
    return doc


def page_count_of(doc: ParsedDocument) -> int | None:
    pages = [b.page for b in doc.blocks if b.page is not None]
    return max(pages) if pages else None


def token_count_of(doc: ParsedDocument) -> int:
    chars = len(TEXT_SEPARATOR.join(b.text for b in doc.blocks))
    return -(-chars // CHARS_PER_TOKEN)


def _revalidate(doc: ParsedDocument) -> ParsedDocument:
    checked: ParsedDocument | None = None
    try:
        checked = ParsedDocument.model_validate(doc.model_dump())
    except ValueError:
        pass
    if checked is None:
        raise _invalid_text_error()
    return checked


async def save_extracted_text(storage: FileStorage, doc: ParsedDocument) -> ExtractedText:
    checked = _revalidate(doc)
    if not checked.blocks:
        raise UnreadableDocumentError(EMPTY_DOCUMENT_MESSAGE, details={"cause": "no_text"})
    key = await storage.save(to_json_bytes(checked))
    return ExtractedText(
        text_path=key,
        page_count=page_count_of(checked),
        token_count=token_count_of(checked),
    )


async def load_extracted_text(storage: FileStorage, text_path: str) -> ParsedDocument:
    return from_json_bytes(await storage.open(text_path))
