"""Spec 2.6.1 unit tests 1-9, 3b and 15 (plus eval case EV-08, file-hash half).

The seed's documents step: manifest, re-run policy, outcome classification, the results table,
and how ``main`` maps results and errors to output and exit codes. No database, no network.
"""

import ast
import asyncio
import hashlib
import re
import uuid
from pathlib import Path
from typing import Any

import pytest

from app.core.config import Settings, load_settings
from app.core.errors import NO_TEXT_LAYER_MESSAGE, UpstreamUnavailableError
from app.models.enums import UserRole
from app.providers.vectors import VectorIndexSetupError
from app.services.ingestion import KB_CATEGORIES
from app.services.ingestion_job import JOB_FAILED_MESSAGE, JOB_UPSTREAM_FAILED_MESSAGE
from scripts import seed, seed_documents
from scripts.seed import SeedError, SeedResult
from scripts.seed_documents import (
    SEED_DOCS_DIR,
    SEED_MANIFEST,
    DocumentsResult,
    SeedDoc,
    SeedDocRow,
    check_manifest,
    classify,
    decide,
    format_table,
)

BACKEND = Path(__file__).resolve().parents[2]
PW = "a-long-enough-password"  # pragma: allowlist secret
PINECONE_KEY = "pcsk-recognisable-key-value-123"  # pragma: allowlist secret

SCANNED = SeedDoc("Scanned_Notice.pdf", "General", expected_error=NO_TEXT_LAYER_MESSAGE)
NORMAL = SeedDoc("Travel_and_Expense.pdf", "Finance")
V1 = SeedDoc("HR_Leave_Policy_v1.pdf", "HR", display_name="HR_Leave_Policy_v2.pdf")
V2 = SeedDoc(
    "HR_Leave_Policy_v2.pdf",
    "HR",
    display_name="HR_Leave_Policy_v2.pdf",
    replaces="HR_Leave_Policy_v1.pdf",
)


def _accounts() -> SeedResult:
    return SeedResult(
        organization_id=uuid.uuid4(),
        organization_created=True,
        admin_id=uuid.uuid4(),
        admin_email="admin@example.com",
        admin_created=True,
        admin_role=UserRole.ADMIN,
    )


def _row(
    file: str = "A.pdf",
    outcome: Any = "ok",
    note: str = "",
    action: Any = "uploaded",
    status: str | None = "ready",
) -> SeedDocRow:
    return SeedDocRow(file, "HR", action, status, outcome, note)


# 1
def test_manifest_matches_seed_docs_FR_2_6_01_FR_2_6_02() -> None:
    check_manifest(SEED_DOCS_DIR, SEED_MANIFEST)
    on_disk = {p.name for p in SEED_DOCS_DIR.iterdir() if p.is_file() and p.name != "README.md"}
    paths = [e.path for e in SEED_MANIFEST]
    assert set(paths) == on_disk
    assert len(paths) == len(set(paths)) == 7
    assert all(e.category in KB_CATEGORIES for e in SEED_MANIFEST)
    by_path = {e.path: e for e in SEED_MANIFEST}
    v1, v2 = by_path["HR_Leave_Policy_v1.pdf"], by_path["HR_Leave_Policy_v2.pdf"]
    assert v2.replaces == v1.path
    assert v1.display_name == v2.display_name == "HR_Leave_Policy_v2.pdf"
    assert paths.index(v1.path) < paths.index(v2.path)
    expecting = [e.path for e in SEED_MANIFEST if e.expected_error is not None]
    assert expecting == ["Scanned_Notice.pdf"]
    assert by_path["Scanned_Notice.pdf"].expected_error == NO_TEXT_LAYER_MESSAGE


# 2
def _case_dir(tmp_path: Path, files: list[str]) -> Path:
    for name in [*files, "README.md", ".gitkeep"]:
        (tmp_path / name).write_bytes(b"x")
    return tmp_path


CASES: list[tuple[str, list[str], tuple[SeedDoc, ...], str]] = [
    ("extra", ["A.txt", "Extra.pdf"], (SeedDoc("A.txt", "HR"),), "Extra.pdf"),
    ("missing", ["A.txt"], (SeedDoc("A.txt", "HR"), SeedDoc("Gone.txt", "HR")), "Gone.txt"),
    ("duplicate", ["A.txt"], (SeedDoc("A.txt", "HR"), SeedDoc("A.txt", "IT")), "A.txt"),
    ("category", ["A.txt"], (SeedDoc("A.txt", "Sales"),), "Sales"),
    (
        "replaces_later",
        ["A.txt", "B.txt"],
        (SeedDoc("A.txt", "HR", replaces="B.txt"), SeedDoc("B.txt", "HR")),
        "B.txt",
    ),
]


@pytest.mark.parametrize(("label", "files", "manifest", "needle"), CASES, ids=[c[0] for c in CASES])
def test_check_manifest_refuses_unknown_or_missing_files_before_io(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    files: list[str],
    manifest: tuple[SeedDoc, ...],
    needle: str,
) -> None:
    seed_dir = _case_dir(tmp_path, files)

    def boom(settings: Settings) -> None:
        raise AssertionError("build_engine must not be called")

    monkeypatch.setattr(seed_documents, "build_engine", boom)
    settings = load_settings()
    with pytest.raises(SeedError) as info:
        asyncio.run(
            seed_documents.run_documents(
                settings, _accounts(), seed_dir=seed_dir, manifest=manifest
            )
        )
    assert needle in str(info.value)


def test_check_manifest_ignores_readme_and_dotfiles(tmp_path: Path) -> None:
    check_manifest(_case_dir(tmp_path, ["A.txt"]), (SeedDoc("A.txt", "HR"),))


# 3
@pytest.mark.parametrize(
    ("entry", "status", "message", "settled", "outcome", "note_has"),
    [
        (NORMAL, "ready", None, True, "ok", ""),
        (NORMAL, "superseded", None, True, "ok", "replaced"),
        (SCANNED, "failed", NO_TEXT_LAYER_MESSAGE, True, "expected_failure", "scanned"),
        (
            SCANNED,
            "failed",
            JOB_UPSTREAM_FAILED_MESSAGE,
            True,
            "failed",
            JOB_UPSTREAM_FAILED_MESSAGE,
        ),
        (SCANNED, "ready", None, True, "failed", "expected to fail"),
        (NORMAL, "failed", JOB_FAILED_MESSAGE, True, "failed", JOB_FAILED_MESSAGE),
        (NORMAL, "processing", None, False, "failed", "still processing"),
    ],
)
def test_classify_outcomes_FR_2_6_02(
    entry: SeedDoc,
    status: str,
    message: str | None,
    settled: bool,
    outcome: str,
    note_has: str,
) -> None:
    got, note = classify(entry, status, message, settled=settled)
    assert got == outcome
    assert note_has in note


# 3b
@pytest.mark.parametrize(
    ("entry", "existing", "predecessor", "successor_known", "expected"),
    [
        (NORMAL, None, None, False, "upload"),
        (NORMAL, "ready", None, False, "skipped"),
        (NORMAL, "superseded", None, False, "skipped"),
        (NORMAL, "failed", None, False, "retry"),
        (SCANNED, "failed", None, False, "retry"),  # replaced below by the message-aware case
        (NORMAL, "pending", None, False, "wait"),
        (NORMAL, "processing", None, False, "wait"),
        (V1, None, None, True, "skipped"),
        (V2, None, "failed", False, "not_uploaded"),
        (V2, None, None, False, "not_uploaded"),
        (V2, None, "processing", False, "not_uploaded"),
        (V2, None, "ready", False, "upload"),
    ],
)
def test_decide_rerun_policy_NFR_2_6_01(
    entry: SeedDoc,
    existing: str | None,
    predecessor: str | None,
    successor_known: bool,
    expected: str,
) -> None:
    if entry is SCANNED:
        # the scanned file is skipped only when its failure is the expected message
        assert decide(entry, existing, predecessor, successor_known, error_message=None) == expected
        assert (
            decide(
                entry,
                existing,
                predecessor,
                successor_known,
                error_message=NO_TEXT_LAYER_MESSAGE,
            )
            == "skipped"
        )
        return
    assert decide(entry, existing, predecessor, successor_known) == expected


# 4
def test_format_table_lists_every_file_and_marks_expected() -> None:
    result = DocumentsResult(
        index_created=True,
        rows=(
            _row("Good.pdf"),
            _row("Old.pdf", status="superseded", note="replaced by a newer version"),
            _row("Scanned_Notice.pdf", outcome="expected_failure", status="failed"),
            _row("Bad.pdf", outcome="failed", status="failed", note="some fixed note"),
        ),
    )
    text = format_table(result)
    lines = text.splitlines()
    header = lines[0]
    for column in ("file", "category", "action", "status", "result"):
        assert column in header
    for name in ("Good.pdf", "Old.pdf", "Scanned_Notice.pdf", "Bad.pdf"):
        assert sum(name in line for line in lines) == 1
    scanned_line = next(ln for ln in lines if "Scanned_Notice.pdf" in ln)
    assert "failed (expected)" in scanned_line
    bad_line = next(ln for ln in lines if "Bad.pdf" in ln)
    assert "FAILED: some fixed note" in bad_line
    assert "2 ready, 1 expected failure(s), 1 failed" in lines[-1]
    assert result.failed_files == ["Bad.pdf"]


# 5-9: main
def _patch_both(
    monkeypatch: pytest.MonkeyPatch,
    accounts: SeedResult,
    docs: DocumentsResult | Exception,
) -> list[str]:
    order: list[str] = []

    async def fake_run(settings: Settings, **kwargs: Any) -> SeedResult:
        order.append("run")
        return accounts

    async def fake_docs(settings: Settings, got: SeedResult, **kwargs: Any) -> DocumentsResult:
        order.append("run_documents")
        assert got is accounts
        if isinstance(docs, Exception):
            raise docs
        return docs

    monkeypatch.setattr(seed, "run", fake_run)
    monkeypatch.setattr(seed, "run_documents", fake_docs)
    return order


def _ok_rows() -> tuple[SeedDocRow, ...]:
    return (
        _row("Travel_and_Expense.pdf"),
        _row("Scanned_Notice.pdf", outcome="expected_failure", status="failed", note="expected"),
    )


def test_main_runs_accounts_then_documents_and_exits_0(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PINECONE_INDEX", "enterprise-intellect")
    order = _patch_both(monkeypatch, _accounts(), DocumentsResult(True, _ok_rows()))
    assert seed.main([]) == 0
    assert order == ["run", "run_documents"]
    out = capsys.readouterr().out
    assert out.index("admin admin@example.com") < out.index(
        'pinecone index "enterprise-intellect" created'
    )
    assert out.index('pinecone index "enterprise-intellect" created') < out.index(
        "Travel_and_Expense"
    )


def test_main_non_scanned_failure_exits_1_and_names_file_error_row(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = (
        _row("Travel_and_Expense.pdf", outcome="failed", status="failed", note=JOB_FAILED_MESSAGE),
    )
    _patch_both(monkeypatch, _accounts(), DocumentsResult(False, rows))
    assert seed.main([]) == 1
    err = capsys.readouterr().err
    assert "seed: Travel_and_Expense.pdf failed:" in err
    assert JOB_FAILED_MESSAGE in err


def test_main_only_expected_scanned_failure_exits_0_FR_2_6_02(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch_both(monkeypatch, _accounts(), DocumentsResult(False, _ok_rows()))
    assert seed.main([]) == 0
    captured = capsys.readouterr()
    scanned = next(ln for ln in captured.out.splitlines() if "Scanned_Notice.pdf" in ln)
    assert "failed (expected)" in scanned
    assert "failed:" not in captured.err


def test_main_skips_documents_when_seed_user_is_not_admin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    accounts = SeedResult(
        organization_id=uuid.uuid4(),
        organization_created=False,
        admin_id=uuid.uuid4(),
        admin_email="admin@example.com",
        admin_created=False,
        admin_role=UserRole.USER,
    )
    order = _patch_both(monkeypatch, accounts, DocumentsResult(False, ()))
    assert seed.main([]) == 1
    assert "not promoted" in capsys.readouterr().err
    assert order == ["run"]


@pytest.mark.parametrize(
    "error",
    [
        VectorIndexSetupError(
            "Pinecone index 'x' has dimension 768 and metric cosine; expected 3072 and cosine"
        ),
        UpstreamUnavailableError(),
        SeedError("Extra.pdf in seed_docs has no category in SEED_MANIFEST"),
    ],
    ids=["setup", "upstream", "seed"],
)
def test_main_vector_or_upstream_errors_exit_1_without_secrets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    monkeypatch.setenv("PINECONE_API_KEY", PINECONE_KEY)
    monkeypatch.setenv("SEED_ADMIN_PASSWORD", PW)
    _patch_both(monkeypatch, _accounts(), error)
    assert seed.main([]) == 1
    err = capsys.readouterr().err
    assert err.startswith("seed:") or "\nseed:" in err
    assert "Traceback" not in err
    assert PINECONE_KEY not in err
    assert PW not in err


# 15
FORBIDDEN_IN_ROUTES = {"delete_organization_namespaces", "delete_namespace", "ensure_index"}


def _names(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            found.add(node.name)
    return found


def _imports(path: Path) -> set[str]:
    mods: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            mods.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    return mods


def test_delete_organization_namespaces_called_only_by_the_seed() -> None:
    for folder in ("app/services", "app/api"):
        for path in (BACKEND / folder).rglob("*.py"):
            assert not (_names(path) & FORBIDDEN_IN_ROUTES), path
    assert "delete_organization_namespaces" in _names(BACKEND / "scripts" / "seed.py")
    for script in ("seed.py", "seed_documents.py"):
        for module in _imports(BACKEND / "scripts" / script):
            assert module.split(".")[0] not in {"pinecone"}, (script, module)
            assert not module.startswith("google.genai"), (script, module)


# EV-08 (file-hash half): the committed bytes match the fact sheet
def _fact_prefixes() -> dict[str, str]:
    text = (BACKEND / "eval" / "corpus_facts.md").read_text(encoding="utf-8")
    prefixes: dict[str, str] = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 5 and re.fullmatch(r"`[0-9a-f]{12}`", cells[-1]):
            prefixes[cells[0]] = cells[-1].strip("`")
    return prefixes


def test_seed_docs_match_corpus_facts_sha256_prefixes_EV_08() -> None:
    prefixes = _fact_prefixes()
    assert prefixes, "no Files table found in corpus_facts.md"
    for entry in SEED_MANIFEST:
        assert entry.path in prefixes, f"{entry.path} has no SHA-256 prefix in corpus_facts.md"
        digest = hashlib.sha256((SEED_DOCS_DIR / entry.path).read_bytes()).hexdigest()
        assert digest.startswith(prefixes[entry.path]), (
            f"{entry.path} changed after corpus_facts.md was checked: re-check the questions "
            "and regenerate the fact sheet; do not edit the expected prefix"
        )
