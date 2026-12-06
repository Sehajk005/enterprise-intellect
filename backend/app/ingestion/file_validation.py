"""Upload validation: size limit and real file type from magic bytes (spec 2.2.1).

Pure and synchronous: no I/O, no logging, no settings lookup. The filename and the
client-declared Content-Type are never inputs. Nothing here puts file bytes in an error.
"""

import io
import lzma
import re
import zipfile
import zlib
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from app.core.errors import FileTooLargeError, UnsupportedFileError


class FileKind(StrEnum):
    PDF = "pdf"
    DOCX = "docx"
    TXT = "txt"


MIME_TYPES: Final[dict[FileKind, str]] = {
    FileKind.PDF: "application/pdf",
    FileKind.DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    FileKind.TXT: "text/plain",
}

CONTENT_TYPES_MAX_BYTES: Final = 1_048_576
_DOCX_MAIN_CT: Final = (
    b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
)
_DOCX_COMPRESSION: Final = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_FORBIDDEN_CONTROLS: Final = re.compile(rb"[\x00-\x08\x0b\x0e-\x1f]")  # allows \t \n \f \r


@dataclass(frozen=True, slots=True)
class DetectedFile:
    kind: FileKind
    mime_type: str
    size_bytes: int


def unsupported_message(max_upload_mb: int) -> str:
    return f"Only PDF, DOCX and TXT files up to {max_upload_mb} MB are supported."


def check_size(size_bytes: int, *, max_upload_mb: int) -> None:
    if size_bytes > max_upload_mb * 1024 * 1024:
        raise FileTooLargeError(unsupported_message(max_upload_mb))


def _is_docx(data: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            try:
                info = zf.getinfo("[Content_Types].xml")
            except KeyError:
                return False
            if info.compress_type not in _DOCX_COMPRESSION:
                return False
            if info.file_size > CONTENT_TYPES_MAX_BYTES:
                return False
            # Bounded read: never trust the declared size; decompress at most N+1 bytes.
            with zf.open(info) as member:
                head = member.read(CONTENT_TYPES_MAX_BYTES + 1)
            if len(head) > CONTENT_TYPES_MAX_BYTES:
                return False
            return _DOCX_MAIN_CT in head
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        RuntimeError,
        NotImplementedError,
        zlib.error,
        lzma.LZMAError,
        EOFError,
        ValueError,
        OSError,
    ):
        return False


def _is_utf8_text(data: bytes) -> bool:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    # In valid UTF-8 a byte below 0x20 is always that ASCII character, so a byte scan in C
    # gives the same verdict as a per-character loop, about 25x faster at 10 MB.
    return _FORBIDDEN_CONTROLS.search(data) is None


def _classify(data: bytes) -> FileKind | None:
    """Return the kind the bytes prove, or None. A ZIP never falls through to the text rule."""
    if data.startswith(b"%PDF-"):
        return FileKind.PDF
    if data.startswith(b"PK\x03\x04"):
        return FileKind.DOCX if _is_docx(data) else None
    if data and _is_utf8_text(data):
        return FileKind.TXT
    return None


def detect_type(data: bytes, *, max_upload_mb: int) -> DetectedFile:
    kind = _classify(data)
    if kind is None:
        raise UnsupportedFileError(unsupported_message(max_upload_mb))
    return DetectedFile(kind=kind, mime_type=MIME_TYPES[kind], size_bytes=len(data))


def validate_upload(data: bytes, *, max_upload_mb: int) -> DetectedFile:
    check_size(len(data), max_upload_mb=max_upload_mb)
    return detect_type(data, max_upload_mb=max_upload_mb)
