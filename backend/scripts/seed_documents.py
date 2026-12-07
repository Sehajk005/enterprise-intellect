"""The seed's documents step (spec 2.6.1, Backend Schema section 8 steps 3 and 4).

After the accounts step: create the Pinecone index if it is missing, then ingest every corpus file
in ``backend/seed_docs/`` into the seed organization's knowledge base through the public
``IngestionService`` (v1 first, then v2 as a Replace). Each ingestion job runs in this process
right after its upload commits, and the step waits until the row settles.

Safe to re-run: a file whose content hash is already in the knowledge base is never uploaded again
(a ``failed`` row is retried instead). This script is a composition root, like ``core/deps.py``:
it builds the providers, the session maker and the service. It never imports a vendor SDK.
"""

import asyncio
import hashlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Final, Literal

from fastapi import BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import build_engine, build_sessionmaker
from app.core.errors import (
    NO_TEXT_LAYER_MESSAGE,
    AppError,
    DuplicateIdenticalError,
)
from app.core.jobs import ingest_document
from app.core.logging import request_id_var
from app.core.scope import Scope
from app.models.document import Document
from app.models.enums import DocScope, UserRole
from app.providers import (
    get_embedding_provider,
    get_file_storage,
    get_job_runner,
    get_vector_index,
)
from app.providers.embeddings import EmbeddingProvider
from app.providers.jobs import JobResources
from app.providers.storage import FileStorage
from app.providers.vectors import VectorIndex
from app.repositories.audit_log import AuditLogRepository
from app.repositories.documents import DocumentRepository
from app.schemas.documents import KbCategory
from app.services.ingestion import KB_CATEGORIES, IngestionService, UploadRequest
from scripts.seed_errors import SeedError

if TYPE_CHECKING:
    from scripts.seed import SeedResult

logger = logging.getLogger("scripts.seed_documents")

SEED_DOCS_DIR: Final = Path(__file__).resolve().parents[1] / "seed_docs"
IGNORED_FILES: Final = frozenset({"README.md"})  # plus any name starting with "."
SETTLE_TIMEOUT_S: Final = 300.0
POLL_INTERVAL_S: Final = 2.0
HR_POLICY_NAME: Final = "HR_Leave_Policy_v2.pdf"  # display name of both versions
SETTLED: Final = frozenset({"ready", "failed", "superseded"})

Action = Literal["uploaded", "replaced", "retried", "skipped", "waited", "not_uploaded"]
Outcome = Literal["ok", "expected_failure", "failed"]
Decision = Literal["upload", "retry", "wait", "skipped", "not_uploaded"]


@dataclass(frozen=True, slots=True)
class SeedDoc:
    path: str  # file name inside seed_docs/
    category: KbCategory | str
    display_name: str | None = None  # stored filename; defaults to path
    replaces: str | None = None  # path of an earlier entry; uploaded with on_conflict="replace"
    expected_error: str | None = None  # the error_message this file must end with

    @property
    def name(self) -> str:
        return self.display_name or self.path


SEED_MANIFEST: Final[tuple[SeedDoc, ...]] = (
    SeedDoc("HR_Leave_Policy_v1.pdf", "HR", display_name=HR_POLICY_NAME),
    SeedDoc(
        "HR_Leave_Policy_v2.pdf",
        "HR",
        display_name=HR_POLICY_NAME,
        replaces="HR_Leave_Policy_v1.pdf",
    ),
    SeedDoc("IT_Acceptable_Use.docx", "IT"),
    SeedDoc("Travel_and_Expense.pdf", "Finance"),
    SeedDoc("Code_of_Conduct.pdf", "Legal"),
    SeedDoc("Remote_Work_Guidelines.txt", "HR"),
    SeedDoc("Scanned_Notice.pdf", "General", expected_error=NO_TEXT_LAYER_MESSAGE),
)


@dataclass(frozen=True, slots=True)
class SeedDocRow:
    file: str
    category: str
    action: Action
    status: str | None
    outcome: Outcome
    note: str


@dataclass(frozen=True, slots=True)
class DocumentsResult:
    index_created: bool
    rows: tuple[SeedDocRow, ...]

    @property
    def failed_files(self) -> list[str]:
        return [r.file for r in self.rows if r.outcome == "failed"]


@dataclass(frozen=True, slots=True)
class SeedProviders:
    """Injection point for tests; ``run_documents`` builds the real ones when it gets none."""

    storage: FileStorage
    vector_index: VectorIndex
    embeddings: EmbeddingProvider


def _ignored(name: str) -> bool:
    return name in IGNORED_FILES or name.startswith(".")


def check_manifest(seed_dir: Path, manifest: Sequence[SeedDoc]) -> None:
    """Refuse a manifest that does not match the files on disk, before any I/O."""
    paths = [e.path for e in manifest]
    for path in paths:
        if paths.count(path) > 1:
            raise SeedError(f"{path} appears more than once in SEED_MANIFEST")
    for entry in manifest:
        if entry.category not in KB_CATEGORIES:
            raise SeedError(
                f"{entry.path} has category '{entry.category}', which is not one of "
                f"{', '.join(sorted(KB_CATEGORIES))}"
            )
    on_disk = sorted(p.name for p in seed_dir.iterdir() if p.is_file() and not _ignored(p.name))
    for name in on_disk:
        if name not in paths:
            raise SeedError(f"{name} in seed_docs has no category in SEED_MANIFEST")
    for path in paths:
        if path not in on_disk:
            raise SeedError(f"{path} is in SEED_MANIFEST but missing from seed_docs")
    earlier: dict[str, SeedDoc] = {}
    for entry in manifest:
        if entry.replaces is not None:
            target = earlier.get(entry.replaces)
            if target is None or target.name != entry.name:
                raise SeedError(
                    f"{entry.path} replaces {entry.replaces}, which is not an earlier "
                    "entry with the same display name"
                )
        earlier[entry.path] = entry


def decide(
    entry: SeedDoc,
    existing: str | None,
    predecessor: str | None,
    successor_known: bool,
    *,
    error_message: str | None = None,
) -> Decision:
    """The whole re-run policy. ``existing`` is the status of the row with this file's hash,
    ``predecessor`` the status of the row of the entry it replaces, ``successor_known`` whether a
    later entry replacing this one is already in the knowledge base."""
    if existing is None:
        if successor_known:
            return "skipped"  # a newer version is present
        if entry.replaces is not None and predecessor != "ready":
            return "not_uploaded"
        return "upload"
    if existing == "failed":
        expected = entry.expected_error is not None and error_message == entry.expected_error
        return "skipped" if expected else "retry"
    if existing in {"pending", "processing"}:
        return "wait"
    return "skipped"


def classify(
    entry: SeedDoc,
    status: str,
    error_message: str | None,
    *,
    settled: bool,
    timeout_s: float = SETTLE_TIMEOUT_S,
) -> tuple[Outcome, str]:
    if not settled:
        return (
            "failed",
            f"still {status} after {timeout_s:g}s; restart the backend to recover it, then re-run",
        )
    if status == "ready":
        if entry.expected_error is not None:
            return "failed", "expected to fail but is ready"
        return "ok", ""
    if status == "superseded":
        return "ok", "replaced by a newer version"
    if entry.expected_error is not None and error_message == entry.expected_error:
        return "expected_failure", "expected (scanned PDF)"
    return "failed", error_message or "failed"


async def wait_until_settled(
    load_status: Callable[[], Awaitable[tuple[str, str | None]]],
    *,
    timeout_s: float,
    interval_s: float,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    clock: Callable[[], float] = monotonic,
) -> tuple[str, str | None, bool]:
    """Poll until the status is ``ready``, ``failed`` or ``superseded``, or time runs out."""
    deadline = clock() + timeout_s
    while True:
        status, message = await load_status()
        if status in SETTLED:
            return status, message, True
        if clock() >= deadline:
            return status, message, False
        await sleep(interval_s)


@dataclass(frozen=True, slots=True)
class _Known:
    id: uuid.UUID
    status: str
    error_message: str | None


def _known(row: Document | None) -> _Known | None:
    return None if row is None else _Known(row.id, row.status, row.error_message)


async def run_documents(
    settings: Settings,
    accounts: "SeedResult",
    *,
    seed_dir: Path = SEED_DOCS_DIR,
    manifest: Sequence[SeedDoc] = SEED_MANIFEST,
    providers: SeedProviders | None = None,
    settle_timeout_s: float = SETTLE_TIMEOUT_S,
    poll_interval_s: float = POLL_INTERVAL_S,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
) -> DocumentsResult:
    check_manifest(seed_dir, manifest)
    data = {e.path: (seed_dir / e.path).read_bytes() for e in manifest}
    hashes = {path: hashlib.sha256(raw).hexdigest() for path, raw in data.items()}

    engine = build_engine(settings)
    sm = build_sessionmaker(engine)
    built = providers is None
    if providers is None:
        providers = SeedProviders(
            storage=get_file_storage(settings),
            vector_index=get_vector_index(settings),
            embeddings=get_embedding_provider(settings),
        )
    # Derived from the seeded admin row, never from input.
    scope = Scope(accounts.organization_id, accounts.admin_id, UserRole.ADMIN)
    token = request_id_var.set("seed-" + uuid.uuid4().hex[:12])
    try:
        index_created = await providers.vector_index.ensure_index(
            dimension=settings.embedding_dim,
            metric="cosine",
            cloud=settings.pinecone_cloud,
            region=settings.pinecone_region,
        )
        runner = _Runner(settings, sm, scope, providers, settle_timeout_s, poll_interval_s, sleep)
        rows: list[SeedDocRow] = []
        for entry in manifest:
            rows.append(await runner.process(entry, manifest, data[entry.path], hashes))
        return DocumentsResult(index_created=index_created, rows=tuple(rows))
    finally:
        request_id_var.reset(token)
        if built:
            await providers.vector_index.aclose()
        await engine.dispose()


class _Runner:
    """Processes one manifest entry at a time (v1 must settle before v2 is uploaded)."""

    def __init__(
        self,
        settings: Settings,
        sm: async_sessionmaker[AsyncSession],
        scope: Scope,
        providers: SeedProviders,
        settle_timeout_s: float,
        poll_interval_s: float,
        sleep: Callable[[float], Awaitable[object]],
    ) -> None:
        self._settings = settings
        self._sm = sm
        self._scope = scope
        self._providers = providers
        self._timeout = settle_timeout_s
        self._interval = poll_interval_s
        self._sleep = sleep

    async def _find(self, content_hash: str) -> _Known | None:
        async with self._sm() as session:
            row = await DocumentRepository(session).find_kb_by_content_hash(
                self._scope, content_hash
            )
            return _known(row)

    async def _decide(
        self, entry: SeedDoc, manifest: Sequence[SeedDoc], hashes: Mapping[str, str]
    ) -> tuple[Decision, _Known | None]:
        existing = await self._find(hashes[entry.path])
        predecessor = None
        if entry.replaces is not None:
            found = await self._find(hashes[entry.replaces])
            predecessor = None if found is None else found.status
        successor_known = False
        for later in manifest:
            if later.replaces == entry.path and await self._find(hashes[later.path]) is not None:
                successor_known = True
        decision = decide(
            entry,
            None if existing is None else existing.status,
            predecessor,
            successor_known,
            error_message=None if existing is None else existing.error_message,
        )
        return decision, existing

    async def process(
        self,
        entry: SeedDoc,
        manifest: Sequence[SeedDoc],
        raw: bytes,
        hashes: Mapping[str, str],
    ) -> SeedDocRow:
        decision, existing = await self._decide(entry, manifest, hashes)
        cat = str(entry.category)
        if decision == "not_uploaded":
            return SeedDocRow(
                entry.path, cat, "not_uploaded", None, "failed", f"{entry.replaces} is not ready"
            )
        if decision == "skipped":
            return self._skipped(entry, existing)
        action: Action
        if decision == "wait":
            action = "waited"
        elif decision == "retry":
            action = "retried"
        else:
            action = "replaced" if entry.replaces else "uploaded"
        try:
            doc_id = await self._submit(decision, entry, raw, existing)
        except DuplicateIdenticalError:
            # a concurrent seed won the race: treat as already present
            return self._skipped(entry, await self._find(hashes[entry.path]))
        except AppError as exc:
            return SeedDocRow(entry.path, cat, action, None, "failed", f"{exc.code}: {exc.message}")
        status, message, settled = await wait_until_settled(
            lambda: self._load(doc_id),
            timeout_s=self._timeout,
            interval_s=self._interval,
            sleep=self._sleep,
        )
        outcome, note = classify(entry, status, message, settled=settled, timeout_s=self._timeout)
        return SeedDocRow(entry.path, cat, action, status, outcome, note)

    async def _submit(
        self, decision: Decision, entry: SeedDoc, raw: bytes, existing: _Known | None
    ) -> uuid.UUID:
        """Start the upload or retry (nothing for ``wait``) and return the row to wait on."""
        if decision == "upload":
            return await self._submit_upload(entry, raw)
        assert existing is not None  # "retry" and "wait" always come with a known row
        if decision == "retry":
            return await self._submit_retry(existing.id)
        return existing.id

    def _skipped(self, entry: SeedDoc, existing: _Known | None) -> SeedDocRow:
        cat = str(entry.category)
        if existing is None:
            return SeedDocRow(entry.path, cat, "skipped", None, "ok", "newer version present")
        outcome, note = classify(entry, existing.status, existing.error_message, settled=True)
        return SeedDocRow(entry.path, cat, "skipped", existing.status, outcome, note)

    async def _load(self, doc_id: uuid.UUID) -> tuple[str, str | None]:
        async with self._sm() as session:
            row = await DocumentRepository(session).get(self._scope, doc_id)
            if row is None:
                return "failed", "the document disappeared during the run"
            return row.status, row.error_message

    def _service(self, session: AsyncSession, tasks: BackgroundTasks) -> IngestionService:
        p = self._providers
        jobs = get_job_runner(
            self._settings,
            background_tasks=tasks,
            sessionmaker=self._sm,
            resources=JobResources(self._settings, p.storage, p.vector_index, p.embeddings),
        )
        return IngestionService(
            DocumentRepository(session),
            p.storage,
            jobs,
            self._settings,
            ingest_job=ingest_document,
            audit=AuditLogRepository(session),
        )

    async def _submit_upload(self, entry: SeedDoc, raw: bytes) -> uuid.UUID:
        tasks = BackgroundTasks()
        async with self._sm() as session, session.begin():
            out = await self._service(session, tasks).start_upload(
                self._scope,
                DocScope.KB,
                UploadRequest(
                    raw,
                    entry.name,
                    str(entry.category),
                    on_conflict="replace" if entry.replaces else None,
                ),
            )
        await tasks()  # the job opens its own sessions, after the upload is committed
        return out.id

    async def _submit_retry(self, doc_id: uuid.UUID) -> uuid.UUID:
        tasks = BackgroundTasks()
        async with self._sm() as session, session.begin():
            out = await self._service(session, tasks).retry(self._scope, DocScope.KB, doc_id)
        await tasks()
        return out.id


def format_table(result: DocumentsResult) -> str:
    """A fixed-width table, one row per manifest entry, then a summary line. Names and the fixed
    messages only: never document text."""

    def result_cell(row: SeedDocRow) -> str:
        if row.outcome == "expected_failure":
            return "failed (expected)"
        if row.outcome == "failed":
            return f"FAILED: {row.note}"
        return "ok"

    header = ("file", "category", "action", "status", "result")
    body = [(r.file, r.category, r.action, r.status or "-", result_cell(r)) for r in result.rows]
    widths = [max(len(str(line[i])) for line in [header, *body]) for i in range(4)]
    lines = [
        "  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(line[:4])) + "  " + line[4]
        for line in [header, *body]
    ]
    ready = sum(r.outcome == "ok" for r in result.rows)
    expected = sum(r.outcome == "expected_failure" for r in result.rows)
    failed = sum(r.outcome == "failed" for r in result.rows)
    lines.append(f"{ready} ready, {expected} expected failure(s), {failed} failed")
    return "\n".join(lines)
