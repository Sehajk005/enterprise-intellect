"""Spec 2.1.5, tests 17-21 (+ EV-14): the PROVIDERS switch and where it may be read."""

import ast
from pathlib import Path

import pytest

from app.core.config import ConfigError, get_settings, load_settings
from app.main import create_app
from app.providers import (
    get_embedding_provider,
    get_file_storage,
    get_llm_provider,
    get_vector_index,
)
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.providers.fake_llm import FakeLLMProvider
from app.providers.fake_storage import TempDirFileStorage
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.gemini_embeddings import GeminiEmbeddingProvider
from app.providers.gemini_llm import GeminiLLMProvider
from app.providers.pinecone_vectors import PineconeVectorIndex
from app.providers.storage import LocalFileStorage
from tests.network_guard import NetworkGuard

APP_DIR = Path(__file__).resolve().parents[2] / "app"
FAKE_CLASSES = {
    "FakeEmbeddingProvider",
    "FakeLLMProvider",
    "InMemoryVectorIndex",
    "TempDirFileStorage",
}
FAKE_MODULES = ("fake_embeddings.py", "fake_llm.py", "fake_vectors.py", "fake_storage.py")


# 17 (EV-13)
def test_providers_setting_defaults_to_live_and_validates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PROVIDERS", raising=False)
    assert load_settings().providers == "live"
    monkeypatch.setenv("PROVIDERS", "fake")
    assert load_settings().providers == "fake"
    monkeypatch.setenv("PROVIDERS", "mock")
    with pytest.raises(ConfigError, match="PROVIDERS"):
        load_settings()


# 18
async def test_FR_2_1_08_fake_switch_selects_every_fake() -> None:
    settings = get_settings()
    assert settings.providers == "fake"
    assert isinstance(get_file_storage(settings), TempDirFileStorage)
    embeddings = get_embedding_provider(settings)
    assert isinstance(embeddings, FakeEmbeddingProvider)
    assert embeddings.dimension == settings.embedding_dim
    assert isinstance(get_vector_index(settings), InMemoryVectorIndex)
    assert isinstance(get_llm_provider(settings), FakeLLMProvider)
    app = create_app()
    try:
        assert isinstance(app.state.vector_index, InMemoryVectorIndex)
    finally:
        await app.state.db_engine.dispose()


# 19 (EV-25)
@pytest.mark.usefixtures("use_live_providers")
async def test_live_switch_selects_real_implementations_without_io(
    network_guard: NetworkGuard, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "live"))
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.providers == "live"
    storage = get_file_storage(settings)
    assert type(storage) is LocalFileStorage
    assert storage.root == (tmp_path / "live").resolve()
    assert isinstance(get_embedding_provider(settings), GeminiEmbeddingProvider)
    assert isinstance(get_llm_provider(settings), GeminiLLMProvider)
    index = get_vector_index(settings)
    try:
        assert isinstance(index, PineconeVectorIndex)
    finally:
        await index.aclose()
    assert network_guard.blocked == []


# 20 (EV-12)
def test_fake_providers_refused_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("COOKIE_SECURE", "true")
    monkeypatch.setenv("JWT_SECRET", "x" * 48)
    monkeypatch.setenv("PROVIDERS", "fake")
    get_settings.cache_clear()
    settings = get_settings()
    for factory in (get_file_storage, get_embedding_provider, get_vector_index, get_llm_provider):
        with pytest.raises(ConfigError, match="PROVIDERS") as exc:
            factory(settings)
        assert "production" in str(exc.value)
    with pytest.raises(ConfigError, match="PROVIDERS") as exc:
        create_app()
    assert "production" in str(exc.value)

    monkeypatch.setenv("PROVIDERS", "live")
    get_settings.cache_clear()
    live = get_settings()
    assert type(get_file_storage(live)) is LocalFileStorage
    assert isinstance(get_embedding_provider(live), GeminiEmbeddingProvider)
    assert isinstance(get_llm_provider(live), GeminiLLMProvider)


def _app_sources() -> list[Path]:
    return sorted(p for p in APP_DIR.rglob("*.py") if "__pycache__" not in p.parts)


def _own_module(path: Path) -> bool:
    return path.parent == APP_DIR / "providers" and path.name in FAKE_MODULES


# 21 (EV-14)
def test_fake_classes_referenced_only_in_providers() -> None:
    init = APP_DIR / "providers" / "__init__.py"
    offenders: list[str] = []
    found_in_init = False
    provider_reads: list[Path] = []
    for path in _app_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        uses_fake = False
        reads_switch = False
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and (node.module or "").startswith("app.providers.fake_")
                or isinstance(node, ast.Import)
                and any(a.name.startswith("app.providers.fake_") for a in node.names)
                or isinstance(node, ast.Name)
                and node.id in FAKE_CLASSES
                or isinstance(node, ast.Attribute)
                and node.attr in FAKE_CLASSES
            ):
                uses_fake = True
            if isinstance(node, ast.Attribute) and node.attr == "providers":
                reads_switch = True
        if reads_switch:
            provider_reads.append(path)
        if uses_fake and path == init:
            found_in_init = True
        elif uses_fake and not _own_module(path):
            offenders.append(str(path.relative_to(APP_DIR)))
    assert found_in_init, "positive control: the factories in providers/__init__.py use the fakes"
    assert offenders == []
    assert init in provider_reads, "positive control: the switch is read in providers/__init__.py"
    assert [p for p in provider_reads if p != init] == []

    for name in FAKE_MODULES:
        tree = ast.parse((APP_DIR / "providers" / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            modules = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            for module in modules:
                assert module.split(".")[0] not in {"google", "pinecone"}, (name, module)
