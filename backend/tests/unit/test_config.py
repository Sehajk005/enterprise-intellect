"""Spec 1.1.1: typed Settings, one cached get_settings(), clear startup errors."""

import os
from pathlib import Path

import pytest

from app.core import config
from app.core.config import ConfigError, Settings, get_settings, load_settings
from app.main import create_app

REQUIRED_VARS = [
    "JWT_SECRET",
    "DATABASE_URL",
    "GEMINI_API_KEY",
    "PINECONE_API_KEY",
    "SEED_ADMIN_PASSWORD",
]
ENV_EXAMPLE = Path(__file__).resolve().parents[3] / ".env.example"


@pytest.fixture
def example_values() -> dict[str, str]:
    if not ENV_EXAMPLE.exists():
        pytest.skip(".env.example not reachable from this working tree")
    values: dict[str, str] = {}
    for raw in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


# --- required variables fail loudly ---------------------------------------------------------


@pytest.mark.parametrize("name", REQUIRED_VARS)
def test_missing_required_variable_fails_with_clear_message(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.delenv(name)

    with pytest.raises(ConfigError) as exc_info:
        load_settings()

    message = str(exc_info.value)
    assert name in message
    assert "Field required" in message
    assert ".env" in message


@pytest.mark.parametrize("name", ["JWT_SECRET", "DATABASE_URL"])
def test_create_app_fails_at_startup_without_required_variable(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.delenv(name)

    with pytest.raises(ConfigError, match=name):
        create_app()


def test_blank_required_variable_counts_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "")

    with pytest.raises(ConfigError, match="GEMINI_API_KEY"):
        load_settings()


# --- parsing and overrides ------------------------------------------------------------------


def test_embedding_dim_parses_env_string_as_int(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMBEDDING_DIM", "3072")

    settings = get_settings()

    assert settings.embedding_dim == 3072
    assert isinstance(settings.embedding_dim, int)


def test_embedding_dim_defaults_to_3072(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EMBEDDING_DIM", raising=False)

    assert get_settings().embedding_dim == 3072


def test_llm_model_defaults_to_gemini_3_5_flash_lite(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LLM_MODEL", raising=False)

    assert get_settings().llm_model == "gemini-3.5-flash-lite"


def test_env_overrides_are_applied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TOP_K", "9")
    monkeypatch.setenv("SIMILARITY_THRESHOLD", "0.7")
    monkeypatch.setenv("COOKIE_SECURE", "true")

    settings = get_settings()

    assert settings.top_k == 9
    assert settings.similarity_threshold == 0.7
    assert settings.cookie_secure is True


def test_env_overrides_do_not_leak_into_the_next_test() -> None:
    settings = get_settings()

    assert settings.top_k == 5
    assert settings.similarity_threshold == 0.5
    assert settings.cookie_secure is False


def test_get_settings_is_cached() -> None:
    assert get_settings() is get_settings()


def test_log_level_is_normalised_to_upper_case(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "debug")

    assert get_settings().log_level == "DEBUG"


def test_max_upload_bytes_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_UPLOAD_MB", "2")

    assert get_settings().max_upload_bytes == 2 * 1024 * 1024


# --- .env.example stays in sync -------------------------------------------------------------


def test_settings_cover_every_env_example_variable(example_values: dict[str, str]) -> None:
    assert set(example_values) == {name.upper() for name in Settings.model_fields}


def test_non_secret_defaults_match_env_example(
    monkeypatch: pytest.MonkeyPatch, example_values: dict[str, str]
) -> None:
    non_secret = [key for key in example_values if key not in REQUIRED_VARS]
    for key in non_secret:
        monkeypatch.delenv(key, raising=False)
    defaults = load_settings()

    for key in non_secret:
        monkeypatch.setenv(key, example_values[key])
    from_example = load_settings()

    for key in non_secret:
        field = key.lower()
        assert getattr(defaults, field) == getattr(from_example, field), key


# --- validation -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("EMBEDDING_DIM", "abc"),
        ("SIMILARITY_THRESHOLD", "1.5"),
        ("LLM_TEMPERATURE", "3"),
        ("APP_ENV", "staging"),
        ("LOG_LEVEL", "LOUD"),
        ("TOP_K", "0"),
        ("ACCESS_TOKEN_TTL_MIN", "-1"),
        ("DATABASE_URL", "postgresql://localhost/db"),
        ("JWT_SECRET", "too-short"),
    ],
)
def test_invalid_value_is_rejected_naming_the_variable(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match=name):
        load_settings()


@pytest.mark.parametrize(
    ("overrides", "named"),
    [
        ({"CHUNK_MIN_TOKENS": "900"}, "CHUNK_MIN_TOKENS"),
        ({"CHUNK_OVERLAP_TOKENS": "500"}, "CHUNK_OVERLAP_TOKENS"),
    ],
)
def test_chunk_size_relationships_are_enforced(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, str], named: str
) -> None:
    for key, value in overrides.items():
        monkeypatch.setenv(key, value)

    with pytest.raises(ConfigError, match=named):
        load_settings()


@pytest.mark.parametrize("value", ["v1", "SA-1", "fixed"])
def test_unknown_CHUNKER_fails_startup_with_config_error(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("CHUNKER", value)

    with pytest.raises(ConfigError, match="CHUNKER"):
        load_settings()
    if value == "v1":
        with pytest.raises(ConfigError, match="CHUNKER"):
            create_app()


def test_chunker_defaults_match_FS_2_3(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("CHUNKER", "CHUNK_MIN_TOKENS", "CHUNK_MAX_TOKENS", "CHUNK_OVERLAP_TOKENS"):
        monkeypatch.delenv(key, raising=False)

    settings = load_settings()

    assert settings.chunker == "sa-1"
    assert settings.chunk_min_tokens == 500
    assert settings.chunk_max_tokens == 800
    assert settings.chunk_overlap_tokens == 100


# --- production guards ----------------------------------------------------------------------


def _production_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("COOKIE_SECURE", "true")
    monkeypatch.setenv("JWT_SECRET", "x" * 48)


def test_valid_production_config_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    _production_env(monkeypatch)

    assert get_settings().is_production is True


def test_production_rejects_the_example_jwt_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    _production_env(monkeypatch)
    monkeypatch.setenv("JWT_SECRET", "change-me-to-a-long-random-string")

    with pytest.raises(ConfigError, match="JWT_SECRET"):
        load_settings()


def test_production_requires_secure_cookies(monkeypatch: pytest.MonkeyPatch) -> None:
    _production_env(monkeypatch)
    monkeypatch.setenv("COOKIE_SECURE", "false")

    with pytest.raises(ConfigError, match="COOKIE_SECURE"):
        load_settings()


# --- secrets never leak ---------------------------------------------------------------------


def test_secret_values_are_masked_everywhere() -> None:
    settings = get_settings()

    for text in (repr(settings), str(settings), settings.model_dump_json()):
        for name in REQUIRED_VARS:
            assert os.environ[name] not in text, name


def test_config_error_does_not_echo_the_bad_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET", "short-LEAKCHECK")

    with pytest.raises(ConfigError) as exc_info:
        load_settings()

    assert "LEAKCHECK" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


# --- .env file ------------------------------------------------------------------------------


def test_env_file_is_read_and_environment_wins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("TOP_K=7\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_FILE", env_file)
    monkeypatch.delenv("TOP_K", raising=False)

    assert load_settings().top_k == 7

    monkeypatch.setenv("TOP_K", "8")

    assert load_settings().top_k == 8


def test_invite_ttl_days_bounded_1_to_30(monkeypatch: pytest.MonkeyPatch) -> None:
    for bad in ("0", "31"):
        monkeypatch.setenv("INVITE_TTL_DAYS", bad)
        with pytest.raises(ConfigError, match="INVITE_TTL_DAYS"):
            load_settings()
    for good in ("1", "30"):
        monkeypatch.setenv("INVITE_TTL_DAYS", good)
        assert load_settings().invite_ttl_days == int(good)
    monkeypatch.delenv("INVITE_TTL_DAYS")
    assert load_settings().invite_ttl_days == 7


# --- embedding instructions and limits (spec 2.1.2, test 28) --------------------------------


def test_embedding_instruction_and_limits_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "EMBEDDING_DOC_INSTRUCTION",
        "EMBEDDING_QUERY_INSTRUCTION",
        "EMBEDDING_BATCH_SIZE",
        "EMBEDDING_TIMEOUT_S",
        "LLM_TIMEOUT_S",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = load_settings()

    assert settings.embedding_doc_instruction == "title: none | text: {text}"
    assert settings.embedding_query_instruction == "task: search result | query: {text}"
    assert settings.embedding_batch_size == 100
    assert settings.embedding_timeout_s == 30.0
    assert settings.llm_timeout_s == 30.0


@pytest.mark.parametrize("name", ["EMBEDDING_DOC_INSTRUCTION", "EMBEDDING_QUERY_INSTRUCTION"])
@pytest.mark.parametrize("value", ["no placeholder here", "{text} and {text}"])
def test_embedding_instruction_needs_text_placeholder_exactly_once(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match=name):
        load_settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("EMBEDDING_BATCH_SIZE", "0"),
        ("EMBEDDING_BATCH_SIZE", "101"),
        ("EMBEDDING_TIMEOUT_S", "0"),
        ("LLM_TIMEOUT_S", "0"),
        ("LLM_TIMEOUT_S", "-1"),
        ("LLM_TIMEOUT_S", "301"),
        ("LLM_TIMEOUT_S", "abc"),
    ],
)
def test_embedding_limits_are_bounded(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match=name):
        load_settings()


def test_max_upload_mb_defaults_to_10_D12(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAX_UPLOAD_MB", raising=False)
    s = load_settings()

    assert s.max_upload_mb == 10
    assert s.max_upload_bytes == 10_485_760
