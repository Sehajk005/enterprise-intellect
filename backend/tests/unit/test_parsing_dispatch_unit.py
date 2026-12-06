"""Parser dispatcher by stored MIME type (spec 2.4.2, tests U1 and U2)."""

from pathlib import Path

import pytest

from app.core.errors import UNREADABLE_DOCUMENT_MESSAGE, UnreadableDocumentError
from app.ingestion.docx_parser import parse_docx
from app.ingestion.file_validation import MIME_TYPES, FileKind
from app.ingestion.parsing import parse_document
from app.ingestion.pdf_parser import parse_pdf
from app.ingestion.txt_parser import parse_txt

SEED = Path(__file__).resolve().parents[2] / "seed_docs"


@pytest.mark.parametrize(
    ("name", "kind", "parser"),
    [
        ("Code_of_Conduct.pdf", FileKind.PDF, parse_pdf),
        ("IT_Acceptable_Use.docx", FileKind.DOCX, parse_docx),
        ("Remote_Work_Guidelines.txt", FileKind.TXT, parse_txt),
    ],
)
def test_parse_document_dispatches_by_stored_mime_type(
    name: str, kind: FileKind, parser: object
) -> None:
    data = (SEED / name).read_bytes()
    assert parse_document(MIME_TYPES[kind], data) == parser(data)  # type: ignore[operator]


def test_parse_document_unknown_mime_type_is_unreadable() -> None:
    with pytest.raises(UnreadableDocumentError) as info:
        parse_document("image/png", b"x")
    err = info.value
    assert err.code == "unprocessable"
    assert err.message == UNREADABLE_DOCUMENT_MESSAGE
    assert err.details == {"cause": "unknown_mime_type"}
