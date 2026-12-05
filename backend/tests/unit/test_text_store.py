"""Unit tests for the extracted text store (spec 2.2.5)."""

import ast
import dataclasses
import json
import logging
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.core.errors import (
    EMPTY_DOCUMENT_MESSAGE,
    UNREADABLE_DOCUMENT_MESSAGE,
    UnreadableDocumentError,
)
from app.ingestion.docx_parser import parse_docx
from app.ingestion.parsed_document import Block, ParsedDocument
from app.ingestion.pdf_parser import parse_pdf
from app.ingestion.text_store import (
    ExtractedText,
    load_extracted_text,
    page_count_of,
    save_extracted_text,
    to_json_bytes,
    token_count_of,
)
from app.ingestion.txt_parser import parse_txt
from app.providers.fake_storage import TempDirFileStorage
from app.providers.storage import (
    KEY_PATTERN,
    FileStorage,
    InvalidStorageKeyError,
    StoredFileNotFoundError,
)

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "seed_docs"
EVAL_UPLOADS = ROOT / "eval" / "uploads"

CORPUS: list[tuple[str, Callable[[bytes], ParsedDocument]]] = [
    ("HR_Leave_Policy_v2.pdf", parse_pdf),
    ("IT_Acceptable_Use.docx", parse_docx),
    ("Remote_Work_Guidelines.txt", parse_txt),
]


@pytest.fixture
def storage(tmp_path: Path) -> TempDirFileStorage:
    return TempDirFileStorage(tmp_path / "store")


def _doc(*blocks: tuple[int | None, str | None, str, str]) -> ParsedDocument:
    return ParsedDocument(
        parser="test",
        blocks=[Block(page=p, section=s, kind=k, text=t) for p, s, k, t in blocks],  # type: ignore[arg-type]
    )


def _parse(
    name: str, parser: Callable[[bytes], ParsedDocument], base: Path = SEED
) -> ParsedDocument:
    return parser((base / name).read_bytes())


def _files(tmp_path: Path) -> list[Path]:
    root = tmp_path / "store"
    return list(root.iterdir()) if root.exists() else []


@pytest.mark.parametrize(("name", "parser"), CORPUS)
async def test_AC_2_2_05_reloaded_corpus_document_has_identical_blocks(
    storage: TempDirFileStorage, name: str, parser: Callable[[bytes], ParsedDocument]
) -> None:
    doc = _parse(name, parser)
    info = await save_extracted_text(storage, doc)
    loaded = await load_extracted_text(storage, info.text_path)
    assert loaded == doc
    assert loaded.parser == doc.parser
    assert loaded.blocks == doc.blocks
    assert [(b.page, b.section, b.kind, b.text) for b in loaded.blocks] == [
        (b.page, b.section, b.kind, b.text) for b in doc.blocks
    ]
    assert loaded.model_dump_json() == doc.model_dump_json()


async def test_AC_2_2_05_reload_preserves_edge_values(storage: TempDirFileStorage) -> None:
    doc = _doc(
        (None, None, "paragraph", "₹15,000 — naïve café"),
        (1, "Sec", "heading", "नीति अवलोकन"),
        (250, "Sec", "paragraph", "emoji 🙂"),
        (1, None, "paragraph", 'quote " and backslash \\ and </script>'),
        (None, "S", "paragraph", "line\nbreak\ttab"),
        (2, "S", "paragraph", "sep arator"),
        (3, "S", "paragraph", "x" * 50_000),
    )
    info = await save_extracted_text(storage, doc)
    loaded = await load_extracted_text(storage, info.text_path)
    assert loaded == doc
    for a, b in zip(loaded.blocks, doc.blocks, strict=True):
        assert a.text == b.text


async def test_AC_2_2_05_round_trip_at_block_cap(storage: TempDirFileStorage) -> None:
    doc = _doc(
        *[
            (i // 50 + 1, "S", "heading" if i % 2 == 0 else "paragraph", f"block {i}")
            for i in range(20_000)
        ]
    )
    info = await save_extracted_text(storage, doc)
    loaded = await load_extracted_text(storage, info.text_path)
    assert loaded == doc
    assert len(loaded.blocks) == 20_000


async def test_FR_2_2_06_stored_file_matches_backend_schema_5(
    storage: TempDirFileStorage,
) -> None:
    doc = _parse("Remote_Work_Guidelines.txt", parse_txt)
    info = await save_extracted_text(storage, doc)
    raw = await storage.open(info.text_path)
    obj = json.loads(raw.decode("utf-8"))
    assert set(obj) == {"parser", "blocks"}
    assert obj["parser"] == "txt"
    for b in obj["blocks"]:
        assert set(b) == {"page", "section", "kind", "text"}
        assert b["page"] is None
    assert obj == doc.model_dump(mode="json")
    assert raw == to_json_bytes(doc)

    pdf = _parse("HR_Leave_Policy_v2.pdf", parse_pdf)
    info = await save_extracted_text(storage, pdf)
    obj = json.loads((await storage.open(info.text_path)).decode("utf-8"))
    assert obj["parser"] == "pypdf"
    assert all(isinstance(b["page"], int) and b["page"] >= 1 for b in obj["blocks"])


async def test_FR_2_2_06_text_path_is_a_new_generated_storage_key(
    storage: TempDirFileStorage, tmp_path: Path
) -> None:
    doc = _parse("Remote_Work_Guidelines.txt", parse_txt)
    first = await save_extracted_text(storage, doc)
    path1 = (tmp_path / "store").resolve() / first.text_path
    before = path1.read_bytes()
    second = await save_extracted_text(storage, doc)
    assert KEY_PATTERN.fullmatch(first.text_path)
    assert KEY_PATTERN.fullmatch(second.text_path)
    assert first.text_path != second.text_path
    assert path1.exists()
    assert (tmp_path / "store").resolve().joinpath(second.text_path).exists()
    assert path1.read_bytes() == before


class _StubStorage:
    def __init__(self) -> None:
        self.saved: list[bytes] = []
        self.opened: list[str] = []
        self.deleted: list[str] = []

    async def save(self, data: bytes) -> str:
        self.saved.append(data)
        return "0" * 32

    async def open(self, key: str) -> bytes:
        self.opened.append(key)
        return self.saved[-1]

    async def delete(self, key: str) -> None:
        self.deleted.append(key)


async def test_FR_2_2_06_save_and_load_go_through_file_storage_only() -> None:
    stub = _StubStorage()
    assert isinstance(stub, FileStorage)
    doc = _doc((1, "A", "heading", "Title"), (1, "A", "paragraph", "Body"))
    info = await save_extracted_text(stub, doc)
    loaded = await load_extracted_text(stub, info.text_path)
    assert stub.saved == [to_json_bytes(doc)]
    assert info.text_path == "0" * 32
    assert stub.opened == ["0" * 32]
    assert stub.deleted == []
    assert loaded == doc


@pytest.mark.parametrize(
    ("name", "pages"),
    [
        ("HR_Leave_Policy_v1.pdf", 8),
        ("HR_Leave_Policy_v2.pdf", 9),
        ("Travel_and_Expense.pdf", 11),
        ("Code_of_Conduct.pdf", 12),
    ],
)
async def test_FR_2_2_06_pdf_page_count_is_the_physical_page_count(
    storage: TempDirFileStorage, name: str, pages: int
) -> None:
    info = await save_extracted_text(storage, _parse(name, parse_pdf))
    assert info.page_count == pages


async def test_FR_2_2_06_page_count_rules(storage: TempDirFileStorage) -> None:
    assert (
        page_count_of(
            _doc(
                (1, None, "paragraph", "a"),
                (1, None, "paragraph", "b"),
                (3, None, "paragraph", "c"),
            )
        )
        == 3
    )
    assert page_count_of(_doc((2, None, "paragraph", "a"))) == 2
    assert (
        page_count_of(_doc((None, None, "paragraph", "a"), (None, None, "paragraph", "b"))) is None
    )
    for name, parser in [
        ("IT_Acceptable_Use.docx", parse_docx),
        ("Remote_Work_Guidelines.txt", parse_txt),
    ]:
        info = await save_extracted_text(storage, _parse(name, parser))
        assert info.page_count is None


async def test_FR_2_2_06_token_count_rule(storage: TempDirFileStorage) -> None:
    assert (
        token_count_of(_doc((None, None, "paragraph", "abcd"), (None, None, "paragraph", "abcde")))
        == 3
    )
    assert token_count_of(_doc((None, None, "paragraph", "a"))) == 1
    assert token_count_of(_doc((None, None, "paragraph", "abcd"))) == 1
    assert token_count_of(_doc((None, None, "paragraph", "abcde"))) == 2
    assert token_count_of(_doc((None, None, "paragraph", "₹₹₹₹"))) == 1
    doc = _parse("Remote_Work_Guidelines.txt", parse_txt)
    info = await save_extracted_text(storage, doc)
    assert info.token_count == math.ceil(len("\n\n".join(b.text for b in doc.blocks)) / 4)
    assert info.token_count > 0
    assert info.token_count == token_count_of(doc)


async def test_FR_2_2_06_token_count_supports_the_summary_limit(
    storage: TempDirFileStorage,
) -> None:
    long = await save_extracted_text(storage, _parse("Long_Report.pdf", parse_pdf, EVAL_UPLOADS))
    brief = await save_extracted_text(
        storage, _parse("Project_Brief_Alpha.pdf", parse_pdf, EVAL_UPLOADS)
    )
    assert long.token_count > 30_000
    assert long.page_count == 79
    assert brief.token_count <= 30_000
    assert brief.page_count == 4


async def test_behaviour_3_empty_or_invalid_document_is_not_stored(
    storage: TempDirFileStorage, tmp_path: Path
) -> None:
    with pytest.raises(UnreadableDocumentError) as ei:
        await save_extracted_text(storage, ParsedDocument(parser="txt", blocks=[]))
    assert ei.value.code == "unprocessable"
    assert ei.value.message == EMPTY_DOCUMENT_MESSAGE
    assert ei.value.details == {"cause": "no_text"}
    assert _files(tmp_path) == []

    bad = ParsedDocument.model_construct(
        parser="",
        blocks=[
            Block.model_construct(page=0, section=None, kind="paragraph", text="SECRET CLAUSE")
        ],
    )
    with pytest.raises(UnreadableDocumentError) as ei:
        await save_extracted_text(storage, bad)
    exc = ei.value
    assert exc.message == UNREADABLE_DOCUMENT_MESSAGE
    assert exc.details == {"cause": "invalid_extracted_text"}
    assert exc.__cause__ is None
    assert exc.__context__ is None
    assert "SECRET" not in str(exc)
    assert _files(tmp_path) == []


def _payload(**over: Any) -> bytes:
    block: dict[str, Any] = {"page": 1, "section": None, "kind": "paragraph", "text": "ok"}
    top: dict[str, Any] = {"parser": "txt"}
    for k, v in over.items():
        if k.startswith("b_"):
            block[k[2:]] = v
        else:
            top[k] = v
    top["blocks"] = [block]
    return json.dumps(top).encode()


_VALID = _payload()
_BAD_PAYLOADS: list[bytes] = [
    b"",
    b"not json SECRET CLAUSE",
    b"[]",
    b'{"parser": "txt"}',
    _payload(version=1),
    _payload(b_chunk=1),
    _payload(b_page=0),
    _payload(b_page="1"),
    _payload(b_kind="table"),
    _payload(b_text=""),
    _payload(parser=""),
    _VALID + b"garbage",
    b"\xff\xfe",
    _payload(b_page=-1, b_text="SECRET CLAUSE"),
]


@pytest.mark.parametrize("payload", _BAD_PAYLOADS)
async def test_error_row_3_invalid_stored_text_raises_unreadable(
    storage: TempDirFileStorage, payload: bytes
) -> None:
    key = await storage.save(payload)
    with pytest.raises(UnreadableDocumentError) as ei:
        await load_extracted_text(storage, key)
    exc = ei.value
    assert exc.code == "unprocessable"
    assert exc.message == UNREADABLE_DOCUMENT_MESSAGE
    assert exc.details == {"cause": "invalid_extracted_text"}
    assert exc.__cause__ is None
    assert exc.__context__ is None
    assert "SECRET" not in str(exc)
    assert "SECRET" not in repr(exc.args)
    assert "SECRET" not in repr(exc.details)


async def test_load_missing_or_bad_key_raises_storage_errors(
    storage: TempDirFileStorage,
) -> None:
    info = await save_extracted_text(storage, _doc((None, None, "paragraph", "hello")))
    await storage.delete(info.text_path)
    with pytest.raises(StoredFileNotFoundError):
        await load_extracted_text(storage, info.text_path)
    with pytest.raises(InvalidStorageKeyError):
        await load_extracted_text(storage, "../../etc/passwd")


async def test_NFR_2_2_03_serialization_is_deterministic(storage: TempDirFileStorage) -> None:
    doc = _parse("IT_Acceptable_Use.docx", parse_docx)
    assert to_json_bytes(doc) == to_json_bytes(doc)
    a = await save_extracted_text(storage, _parse("IT_Acceptable_Use.docx", parse_docx))
    b = await save_extracted_text(storage, _parse("IT_Acceptable_Use.docx", parse_docx))
    assert await storage.open(a.text_path) == await storage.open(b.text_path)
    assert a.token_count == b.token_count
    assert a.page_count == b.page_count


async def test_NFR_2_2_02_store_logs_no_document_text(
    storage: TempDirFileStorage, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    doc = _parse("Remote_Work_Guidelines.txt", parse_txt)
    info = await save_extracted_text(storage, doc)
    await load_extracted_text(storage, info.text_path)
    key = await storage.save(
        b'{"parser":"txt","blocks":[{"page":0,"section":null,"kind":"paragraph","text":"SECRET CLAUSE"}]}'
    )
    with pytest.raises(UnreadableDocumentError):
        await load_extracted_text(storage, key)
    bad = ParsedDocument.model_construct(
        parser="",
        blocks=[
            Block.model_construct(page=0, section=None, kind="paragraph", text="SECRET CLAUSE")
        ],
    )
    with pytest.raises(UnreadableDocumentError):
        await save_extracted_text(storage, bad)
    with pytest.raises(UnreadableDocumentError):
        await save_extracted_text(storage, ParsedDocument(parser="txt", blocks=[]))
    for rec in caplog.records:
        blob = " ".join([rec.getMessage(), *(str(v) for v in rec.__dict__.values())]).lower()
        for needle in ("orbitra", "inr 15,000", "secret"):
            assert needle not in blob


def test_text_store_layering() -> None:
    tree = ast.parse((ROOT / "app" / "ingestion" / "text_store.py").read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    forbidden = (
        "logging",
        "sqlalchemy",
        "pinecone",
        "pypdf",
        "docx",
        "app.api",
        "app.repositories",
        "app.services",
        "app.core.config",
    )
    for n in names:
        assert not any(n == f or n.startswith(f + ".") for f in forbidden), n
        if n.startswith("app.providers"):
            assert n == "app.providers.storage", n


async def test_extracted_text_is_immutable_and_save_does_not_change_the_document(
    storage: TempDirFileStorage,
) -> None:
    doc = _parse("Remote_Work_Guidelines.txt", parse_txt)
    before = doc.model_copy(deep=True)
    info = await save_extracted_text(storage, doc)
    assert isinstance(info, ExtractedText)
    with pytest.raises(dataclasses.FrozenInstanceError):
        info.token_count = 1  # type: ignore[misc]
    assert doc == before
