"""Spec 2.1.5, tests 11-14: the temp-dir fake FileStorage."""

import re
import tempfile
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.providers.fake_storage import TempDirFileStorage
from app.providers.storage import FileStorage, InvalidStorageKeyError, StoredFileNotFoundError


# 11
async def test_FR_2_1_08_temp_storage_round_trip() -> None:
    fs = TempDirFileStorage()
    assert isinstance(fs, FileStorage)
    key = await fs.save(b"hello bytes")
    assert re.fullmatch(r"[0-9a-f]{32}", key)
    assert await fs.open(key) == b"hello bytes"
    await fs.delete(key)
    assert not (fs.root / key).exists()
    with pytest.raises(StoredFileNotFoundError):
        await fs.open(key)


# 12
async def test_temp_storage_shares_one_root_per_process_outside_storage_dir() -> None:
    a = TempDirFileStorage()
    b = TempDirFileStorage()
    assert a.root == b.root
    assert a.root.is_relative_to(Path(tempfile.gettempdir()).resolve())
    assert a.root != get_settings().storage_dir.resolve()
    key = await a.save(b"shared")
    assert await b.open(key) == b"shared"
    await a.delete(key)


# 13 (edge: traversal)
async def test_temp_storage_rejects_traversal_keys() -> None:
    fs = TempDirFileStorage()
    with pytest.raises(InvalidStorageKeyError):
        await fs.open("../../etc/passwd")
    with pytest.raises(InvalidStorageKeyError):
        await fs.delete("..\\..\\x")


# 14
async def test_temp_storage_accepts_explicit_root(tmp_path: Path) -> None:
    fs = TempDirFileStorage(tmp_path)
    key = await fs.save(b"direct")
    assert (tmp_path.resolve() / key).read_bytes() == b"direct"
