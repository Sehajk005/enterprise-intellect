"""Unit tests for upload validation (spec 2.2.1): size and magic-byte type checks."""

import dataclasses
import io
import zipfile
from pathlib import Path
from typing import Any

import pytest

from app.core.errors import AppError, FileTooLargeError, UnsupportedFileError
from app.ingestion.file_validation import (
    MIME_TYPES,
    DetectedFile,
    FileKind,
    check_size,
    validate_upload,
)

SEED = Path(__file__).resolve().parents[2] / "seed_docs"
EVAL_UPLOADS = Path(__file__).resolve().parents[2] / "eval" / "uploads"
MB = 1024 * 1024
MSG = "Only PDF, DOCX and TXT files up to 10 MB are supported."
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + bytes(17)
WORD_CT = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"


def _zip(members: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as zf:
        for name, content in members.items():
            zf.writestr(name, content)
    return buf.getvalue()


def _types(ct: str) -> bytes:
    return (
        '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        f'content-types"><Override PartName="/word/document.xml" ContentType="{ct}"/></Types>'
    ).encode()


def _v(data: bytes, mb: int = 10) -> DetectedFile:
    return validate_upload(data, max_upload_mb=mb)


def test_AC_2_2_01_png_renamed_pdf_is_rejected_415() -> None:
    with pytest.raises(UnsupportedFileError) as ei:
        _v(PNG)
    exc = ei.value
    assert not isinstance(exc, FileTooLargeError)
    assert exc.status_code == 415
    assert exc.code == "unsupported_file"
    assert exc.message == MSG
    assert exc.details == {}


def test_AC_2_2_01_11_mb_file_is_rejected_413() -> None:
    data = b"%PDF-1.7\n".ljust(11 * MB, b"0")
    with pytest.raises(FileTooLargeError) as ei:
        _v(data)
    assert ei.value.status_code == 413
    assert ei.value.code == "unsupported_file"
    assert ei.value.message == MSG


_CORPUS = [
    (SEED / "HR_Leave_Policy_v1.pdf", FileKind.PDF),
    (SEED / "HR_Leave_Policy_v2.pdf", FileKind.PDF),
    (SEED / "Travel_and_Expense.pdf", FileKind.PDF),
    (SEED / "Code_of_Conduct.pdf", FileKind.PDF),
    (SEED / "Scanned_Notice.pdf", FileKind.PDF),
    (EVAL_UPLOADS / "Project_Brief_Alpha.pdf", FileKind.PDF),
    (EVAL_UPLOADS / "Long_Report.pdf", FileKind.PDF),
    (SEED / "IT_Acceptable_Use.docx", FileKind.DOCX),
    (EVAL_UPLOADS / "Vendor_Contract_Beta.docx", FileKind.DOCX),
    (SEED / "Remote_Work_Guidelines.txt", FileKind.TXT),
]


@pytest.mark.parametrize(("path", "kind"), _CORPUS, ids=[p.name for p, _ in _CORPUS])
def test_AC_2_2_01_valid_corpus_files_pass(path: Path, kind: FileKind) -> None:
    data = path.read_bytes()
    assert _v(data) == DetectedFile(kind, MIME_TYPES[kind], len(data))


def test_FR_2_2_01_size_limit_boundary() -> None:
    ok = _v(b"a" * 10_485_760)
    assert ok.kind == FileKind.TXT
    assert ok.size_bytes == 10_485_760
    with pytest.raises(FileTooLargeError):
        _v(b"a" * 10_485_761)


def test_FR_2_2_01_size_is_checked_before_type() -> None:
    with pytest.raises(FileTooLargeError):
        _v(PNG.ljust(11 * MB, b"\x00"))


def test_FR_2_2_01_limit_and_message_follow_configured_mb() -> None:
    msg = "Only PDF, DOCX and TXT files up to 1 MB are supported."
    with pytest.raises(FileTooLargeError) as ei:
        _v(b"a" * (MB + 1), mb=1)
    assert ei.value.message == msg
    assert _v(b"a" * MB, mb=1).kind == FileKind.TXT
    with pytest.raises(FileTooLargeError) as ei2:
        check_size(MB + 1, max_upload_mb=1)
    assert ei2.value.message == msg


def test_edge_empty_file_is_rejected_415() -> None:
    with pytest.raises(UnsupportedFileError) as ei:
        _v(b"")
    assert ei.value.status_code == 415
    assert ei.value.code == "unsupported_file"
    assert ei.value.message == MSG


_NOT_DOCX = {
    "plain_zip": {"a.txt": b"hi"},
    "no_content_types": {"word/document.xml": b"<w:document/>"},
    "xlsx": {
        "[Content_Types].xml": _types(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
        )
    },
    "pptx": {
        "[Content_Types].xml": _types(
            "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
        )
    },
    "docm": {
        "[Content_Types].xml": _types("application/vnd.ms-word.document.macroEnabled.main+xml")
    },
    "dotx": {
        "[Content_Types].xml": _types(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml"
        )
    },
    "odt": {"mimetype": b"application/vnd.oasis.opendocument.text"},
}


@pytest.mark.parametrize("members", list(_NOT_DOCX.values()), ids=list(_NOT_DOCX))
def test_edge_zip_that_is_not_docx_is_rejected_415(members: dict[str, bytes]) -> None:
    with pytest.raises(UnsupportedFileError) as ei:
        _v(_zip(members))
    assert ei.value.status_code == 415
    assert ei.value.code == "unsupported_file"


def test_edge_minimal_docx_built_in_memory_passes() -> None:
    data = _zip({"[Content_Types].xml": _types(WORD_CT), "word/document.xml": b"<w:document/>"})
    d = _v(data)
    assert d.kind == FileKind.DOCX
    assert d.mime_type == MIME_TYPES[FileKind.DOCX]


_TRUNCATED = (SEED / "IT_Acceptable_Use.docx").read_bytes()
_TRUNCATED = _TRUNCATED[: len(_TRUNCATED) // 2]


@pytest.mark.parametrize(
    "data", [b"PK\x03\x04" + b"\xff" * 200, _TRUNCATED], ids=["garbage", "truncated"]
)
def test_edge_corrupt_or_truncated_zip_is_rejected_415(data: bytes) -> None:
    with pytest.raises(UnsupportedFileError) as ei:
        _v(data)
    assert ei.value.status_code == 415


def test_edge_oversized_content_types_member_is_rejected_415(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ct = WORD_CT.encode().ljust(1_048_577, b" ")
    data = _zip({"[Content_Types].xml": ct})
    assert len(data) < 100_000
    calls: list[Any] = []
    orig_read, orig_open = zipfile.ZipFile.read, zipfile.ZipFile.open

    def spy_read(self: zipfile.ZipFile, *a: Any, **k: Any) -> bytes:
        calls.append("read")
        return orig_read(self, *a, **k)

    def spy_open(self: zipfile.ZipFile, *a: Any, **k: Any) -> Any:
        calls.append("open")
        return orig_open(self, *a, **k)

    monkeypatch.setattr(zipfile.ZipFile, "read", spy_read)
    monkeypatch.setattr(zipfile.ZipFile, "open", spy_open)
    with pytest.raises(UnsupportedFileError) as ei:
        _v(data)
    assert ei.value.status_code == 415
    assert calls == []


@pytest.mark.parametrize(
    "data",
    [
        "Café policy\n".encode("cp1252"),
        "Leave policy\n".encode("utf-16"),
        "Leave policy\n".encode("utf-16-le"),
    ],
    ids=["cp1252", "utf16_bom", "utf16_le"],
)
def test_edge_non_utf8_text_is_rejected_415(data: bytes) -> None:
    with pytest.raises(UnsupportedFileError) as ei:
        _v(data)
    assert ei.value.status_code == 415
    assert ei.value.code == "unsupported_file"


@pytest.mark.parametrize(
    "text",
    [
        "﻿Café – policy\n",
        "Ünïcödé 日本語\r\nline 2\tx\n",
        "BMI guidance for staff\n",
        "MZ office notes\n",
        "GIF budget\n",
    ],
)
def test_utf8_text_variants_pass(text: str) -> None:
    d = _v(text.encode("utf-8"))
    assert d.kind == FileKind.TXT
    assert d.mime_type == "text/plain"


@pytest.mark.parametrize(
    "data",
    [
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00",
        b"GIF89a\x01\x00\x01\x00\x00\x00\x00",
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(8),
        b"MZ\x90\x00\x03\x00",
        b"\x1f\x8b\x08\x00",
        b"abc\x00def",
        b"abc\x01def",
    ],
    ids=["jpeg", "gif", "ole", "exe", "gzip", "nul", "control"],
)
def test_other_binary_formats_are_rejected_415(data: bytes) -> None:
    with pytest.raises(UnsupportedFileError) as ei:
        _v(data)
    assert ei.value.status_code == 415


def test_edge_corrupt_pdf_with_valid_signature_passes_validation() -> None:
    assert _v(b"%PDF-1.7\n" + b"\xff\xfe garbage").kind == FileKind.PDF
    assert _v((SEED / "HR_Leave_Policy_v2.pdf").read_bytes()[:1000]).kind == FileKind.PDF


@pytest.mark.parametrize(
    "path",
    [
        SEED / "HR_Leave_Policy_v1.pdf",
        SEED / "IT_Acceptable_Use.docx",
        SEED / "Remote_Work_Guidelines.txt",
    ],
    ids=lambda p: p.name,
)
def test_NFR_2_2_03_validation_is_deterministic(path: Path) -> None:
    data = path.read_bytes()
    first = _v(data)
    second = _v(bytes(bytearray(data)))
    assert first == second
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.kind = FileKind.TXT  # type: ignore[misc]


_MARKER = b"CONFIDENTIAL-MARKER-7731"


@pytest.mark.parametrize(
    "data",
    [_MARKER + b" salary table \xff\xfe", (_MARKER + b" ").ljust(11 * MB, b"x")],
    ids=["415", "413"],
)
def test_NFR_2_2_02_rejection_carries_no_file_content(data: bytes) -> None:
    with pytest.raises(UnsupportedFileError) as ei:
        _v(data)
    exc = ei.value
    marker = _MARKER.decode()
    assert marker not in str(exc)
    assert marker not in exc.message
    assert marker not in repr(exc.details)
    assert marker not in repr(exc.args)
    assert exc.__cause__ is None
    assert exc.__suppress_context__ is True or exc.__context__ is None


def test_unsupported_file_error_classes_D4() -> None:
    a, b = UnsupportedFileError(), FileTooLargeError()
    assert (a.status_code, b.status_code) == (415, 413)
    assert a.code == b.code == "unsupported_file"
    assert a.message == b.message == MSG
    assert issubclass(FileTooLargeError, UnsupportedFileError)
    assert issubclass(UnsupportedFileError, AppError)
    assert a.commit_on_error is False
    assert b.commit_on_error is False


@pytest.mark.parametrize("method", [zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_lying_header_zip_bomb_is_bounded_CR01(method: int) -> None:
    import struct
    import tracemalloc

    body = _types(WORD_CT) + b" " * 60_000_000
    data = bytearray(_zip({"[Content_Types].xml": body}, method))
    struct.pack_into("<I", data, 22, 200)
    cd = data.rindex(b"PK\x01\x02")
    struct.pack_into("<I", data, cd + 24, 200)
    tracemalloc.start()
    try:
        with pytest.raises(UnsupportedFileError):
            _v(bytes(data))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 16 * MB


def test_corrupt_lzma_member_is_415_WR01() -> None:
    data = bytearray(_zip({"[Content_Types].xml": _types(WORD_CT)}, zipfile.ZIP_LZMA))
    start = 30 + len("[Content_Types].xml") + 4
    data[start : start + 36] = b"\xff" * 36
    with pytest.raises(UnsupportedFileError):
        _v(bytes(data))
