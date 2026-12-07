"""Unit tests for FileStorage (spec 2.1.1). Local disk only, no network, no DB."""

import asyncio
import inspect
import logging
import os
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest

from app.core import config
from app.core.logging import JsonFormatter
from app.providers import get_file_storage
from app.providers.storage import (
    KEY_PATTERN,
    FileStorage,
    InvalidStorageKeyError,
    LocalFileStorage,
    StorageError,
    StoredFileNotFoundError,
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture
def s(root: Path) -> LocalFileStorage:
    return LocalFileStorage(root)


async def test_save_then_open_returns_identical_bytes(s: LocalFileStorage) -> None:
    data = bytes(range(256)) * 4096
    key = await s.save(data)
    assert await s.open(key) == data


async def test_save_uses_generated_key_and_writes_only_under_root(
    s: LocalFileStorage, root: Path, tmp_path: Path
) -> None:
    before = set(os.listdir(tmp_path.parent))
    key = await s.save(b"hello")
    assert KEY_PATTERN.fullmatch(key)
    assert (root / key).read_bytes() == b"hello"
    assert os.listdir(root) == [key]
    assert set(os.listdir(tmp_path.parent)) == before


async def test_same_bytes_saved_twice_get_different_keys(s: LocalFileStorage) -> None:
    k1 = await s.save(b"same")
    k2 = await s.save(b"same")
    assert k1 != k2
    assert await s.open(k1) == b"same"
    assert await s.open(k2) == b"same"


async def test_empty_bytes_round_trip(s: LocalFileStorage) -> None:
    key = await s.save(b"")
    assert await s.open(key) == b""


async def test_delete_removes_file(s: LocalFileStorage, root: Path) -> None:
    key = await s.save(b"x")
    await s.delete(key)
    assert not (root / key).exists()
    with pytest.raises(StoredFileNotFoundError):
        await s.open(key)


async def test_delete_missing_key_is_noop(s: LocalFileStorage) -> None:
    await s.delete(uuid4().hex)
    key = await s.save(b"x")
    await s.delete(key)
    await s.delete(key)


async def test_open_unknown_key_raises_stored_file_not_found(
    s: LocalFileStorage, root: Path
) -> None:
    with pytest.raises(StoredFileNotFoundError) as ei:
        await s.open(uuid4().hex)
    assert isinstance(ei.value, StorageError)
    assert str(root) not in str(ei.value)


def test_save_takes_no_filename() -> None:
    for cls in (FileStorage, LocalFileStorage):
        assert list(inspect.signature(cls.save).parameters) == ["self", "data"]


_HEX = "a" * 32
BAD_KEYS = [
    "../../etc/passwd",
    "..\\..\\Windows\\win.ini",
    "/etc/passwd",
    "C:\\Windows\\win.ini",
    "..",
    "",
    "a/" + _HEX,
    "A" * 32,
    "a" * 31,
    "a" * 33,
    _HEX + ".tmp",
]


@pytest.mark.parametrize("bad", BAD_KEYS)
async def test_open_rejects_traversal_and_malformed_keys(s: LocalFileStorage, bad: str) -> None:
    with pytest.raises(InvalidStorageKeyError):
        await s.open(bad)


async def test_delete_rejects_traversal_and_leaves_outside_file(
    s: LocalFileStorage, tmp_path: Path
) -> None:
    await s.save(b"seed")
    sentinel = tmp_path / "secret.txt"
    sentinel.write_bytes(b"keep")
    for bad in ("../secret.txt", "../../etc/passwd"):
        with pytest.raises(InvalidStorageKeyError):
            await s.delete(bad)
    assert sentinel.read_bytes() == b"keep"


async def test_root_created_on_first_save(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b"
    st = LocalFileStorage(target)
    assert not target.exists()
    key = await st.save(b"d")
    assert target.is_dir()
    assert await st.open(key) == b"d"


async def test_relative_root_is_resolved_to_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    st = LocalFileStorage(Path("./storage"))
    assert st.root.is_absolute()
    assert st.root == (tmp_path / "storage").resolve()
    key = await st.save(b"abc")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert await st.open(key) == b"abc"


async def test_failed_write_leaves_no_partial_file(
    s: LocalFileStorage, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("app.providers.storage.os.replace", boom)
    with pytest.raises(OSError, match="disk full"):
        await s.save(b"data")
    assert os.listdir(root) == []


async def test_cancelled_save_leaves_no_orphan_file(
    s: LocalFileStorage, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = Path.write_bytes

    def slow_write(self: Path, data: bytes) -> int:
        time.sleep(0.3)
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", slow_write)
    task = asyncio.create_task(s.save(b"CONFIDENTIAL"))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.6)
    assert os.listdir(root) == []


async def test_cancelled_save_orphan_removed_when_all_tasks_cancelled(
    s: LocalFileStorage, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = Path.write_bytes
    started, finished = threading.Event(), threading.Event()

    def slow_write(self: Path, data: bytes) -> int:
        started.set()
        time.sleep(0.2)
        n = real_write(self, data)
        finished.set()
        return n

    monkeypatch.setattr(Path, "write_bytes", slow_write)
    task = asyncio.create_task(s.save(b"CONFIDENTIAL"))
    assert await asyncio.to_thread(started.wait, 5)
    for t in asyncio.all_tasks():
        if t is not asyncio.current_task():
            t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(finished.wait, 5)
    await asyncio.sleep(0.05)
    assert os.listdir(root) == []


async def test_storage_never_logs_content(
    s: LocalFileStorage, root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    key = await s.save(b"CONFIDENTIAL-DOC-TEXT-7f3c")
    await s.open(key)
    await s.delete(key)
    assert "CONFIDENTIAL-DOC-TEXT-7f3c" not in caplog.text
    assert str(root) not in caplog.text
    # Production writes `extra` fields via JsonFormatter; check that channel too.
    assert caplog.records
    fmt = JsonFormatter()
    for rec in caplog.records:
        out = fmt.format(rec)
        assert "CONFIDENTIAL-DOC-TEXT-7f3c" not in out
        assert str(root) not in out
        assert all("CONFIDENTIAL-DOC-TEXT-7f3c" not in repr(v) for v in rec.__dict__.values())


@pytest.mark.usefixtures("use_live_providers")
async def test_factory_builds_local_storage_from_storage_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "cfg"))
    config.get_settings.cache_clear()
    try:
        fs = get_file_storage(config.get_settings())
        assert isinstance(fs, LocalFileStorage)
        assert isinstance(fs, FileStorage)
        assert fs.root == (tmp_path / "cfg").resolve()
        key = await fs.save(b"rt")
        assert await fs.open(key) == b"rt"
    finally:
        config.get_settings.cache_clear()
