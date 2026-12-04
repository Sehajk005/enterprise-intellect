"""Fake FileStorage for tests and offline work (spec 2.1.5, FR-2.1-08).

Same key rules as ``LocalFileStorage``, but rooted in one temp directory per process (so a file
saved by a request can be opened by a background job that built its own storage), removed at
exit. ``STORAGE_DIR`` is ignored, so a test run never writes into ``./storage``.
Selected by ``PROVIDERS=fake``; never used in production.
"""

import atexit
import functools
import shutil
import tempfile
from pathlib import Path

from app.providers.storage import LocalFileStorage


@functools.cache
def _process_temp_root() -> Path:
    path = Path(tempfile.mkdtemp(prefix="ei-fake-storage-"))
    atexit.register(shutil.rmtree, path, ignore_errors=True)
    return path


class TempDirFileStorage(LocalFileStorage):
    def __init__(self, root: Path | None = None) -> None:
        super().__init__(root if root is not None else _process_temp_root())
