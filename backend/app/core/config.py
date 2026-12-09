"""Typed application settings.

Every variable in ``.env.example`` (TRD section 14) is one field here. Values come from the
process environment first, then from the repo-root ``.env`` file. Secrets are required and
have no default; everything else defaults to the value in ``.env.example``.

Use ``get_settings()`` everywhere (or ``Depends(get_settings)`` in routes). It builds the
settings once and caches them, and a bad or missing variable stops startup with a readable
``ConfigError`` that never prints secret values.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import (
    Field,
    NonNegativeInt,
    PositiveInt,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

# Repo-root .env when running locally from backend/. Inside the Docker image this resolves to
# /.env, which does not exist and is ignored: Compose injects the variables instead.
# Tests set this to None so they never read a developer's real .env.
ENV_FILE: Path | None = Path(__file__).resolve().parents[3] / ".env"

_EXAMPLE_JWT_SECRET = "change-me-to-a-long-random-string"  # pragma: allowlist secret


class ConfigError(RuntimeError):
    """Raised at startup when the configuration is missing or invalid."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file_encoding="utf-8",
        case_sensitive=False,
        # .env also holds variables that are not app settings (DB_HOST_PORT, ...).
        extra="ignore",
        # A blank "GEMINI_API_KEY=" counts as missing, not as an empty key.
        env_ignore_empty=True,
        frozen=True,
    )

    # --- App ---------------------------------------------------------------------------------
    app_env: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    # str, not HttpUrl: HttpUrl appends a trailing "/" which breaks origin comparison.
    frontend_origin: str = "http://localhost:5173"
    cookie_secure: bool = False
    # "live" = Gemini, Pinecone and STORAGE_DIR; "fake" = in-process fakes for tests/offline work.
    # Refused in production by the provider factories (app/providers/__init__.py).
    providers: Literal["live", "fake"] = "live"

    # --- Database ----------------------------------------------------------------------------
    database_url: SecretStr

    # --- Auth --------------------------------------------------------------------------------
    jwt_secret: SecretStr = Field(min_length=32)
    access_token_ttl_min: PositiveInt = 15
    refresh_token_ttl_days: PositiveInt = 7
    admin_token_ttl_min: PositiveInt = 15
    passkey_max_attempts: PositiveInt = 5
    passkey_lock_min: PositiveInt = 15
    invite_ttl_days: int = Field(default=7, ge=1, le=30)

    # --- Seed --------------------------------------------------------------------------------
    seed_org_name: str = "Acme Corp"
    seed_admin_email: str = "admin@example.com"
    seed_admin_password: SecretStr

    # --- Gemini ------------------------------------------------------------------------------
    gemini_api_key: SecretStr
    llm_model: str = "gemini-3.5-flash-lite"
    embedding_model: str = "gemini-embedding-2"
    embedding_dim: PositiveInt = 3072
    llm_temperature: float = Field(default=0.2, ge=0, le=2)
    max_output_tokens: PositiveInt = 1024
    llm_timeout_s: float = Field(default=30.0, gt=0, le=300)
    # Task instructions for gemini-embedding-2; "{text}" is replaced by the chunk or question.
    embedding_doc_instruction: str = "title: none | text: {text}"
    embedding_query_instruction: str = "task: search result | query: {text}"
    embedding_batch_size: int = Field(default=100, ge=1, le=100)  # batchEmbedContents cap
    embedding_timeout_s: float = Field(default=30.0, gt=0, le=300)

    # --- Pinecone ----------------------------------------------------------------------------
    pinecone_api_key: SecretStr
    pinecone_index: str = "enterprise-intellect"
    pinecone_cloud: str = "aws"
    pinecone_region: str = "us-east-1"

    # --- RAG ---------------------------------------------------------------------------------
    top_k: PositiveInt = 5
    similarity_threshold: float = Field(default=0.5, ge=0, le=1)
    history_messages: NonNegativeInt = 6
    history_max_tokens: PositiveInt = 3000
    chunker: Literal["sa-1"] = "sa-1"
    chunk_min_tokens: PositiveInt = 500
    chunk_max_tokens: PositiveInt = 800
    chunk_overlap_tokens: NonNegativeInt = 100

    # --- Files -------------------------------------------------------------------------------
    storage_dir: Path = Path("./storage")
    max_upload_mb: PositiveInt = 10
    summary_max_tokens: PositiveInt = 30000

    # --- Validation --------------------------------------------------------------------------

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_case_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("embedding_doc_instruction", "embedding_query_instruction")
    @classmethod
    def _require_text_placeholder(cls, value: str) -> str:
        if value.count("{text}") != 1:
            raise ValueError("must contain {text} exactly once")
        return value

    @field_validator("database_url")
    @classmethod
    def _require_asyncpg_url(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql+asyncpg://"):
            raise ValueError("must start with postgresql+asyncpg://")
        return value

    @model_validator(mode="after")
    def _check_relationships(self) -> "Settings":
        if self.chunk_min_tokens > self.chunk_max_tokens:
            raise ValueError("CHUNK_MIN_TOKENS must not be greater than CHUNK_MAX_TOKENS")
        if self.chunk_overlap_tokens >= self.chunk_min_tokens:
            raise ValueError("CHUNK_OVERLAP_TOKENS must be smaller than CHUNK_MIN_TOKENS")
        if self.is_production:
            if not self.cookie_secure:
                raise ValueError("COOKIE_SECURE must be true when APP_ENV=production")
            if self.jwt_secret.get_secret_value() == _EXAMPLE_JWT_SECRET:
                raise ValueError(
                    "JWT_SECRET must not be the .env.example placeholder in production"
                )
        return self

    # --- Helpers -----------------------------------------------------------------------------

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


def load_settings() -> Settings:
    """Build Settings from the environment and ``.env``; raise ConfigError if invalid.

    The message lists only variable names and pydantic's reason, never the offending value,
    and the original exception is dropped (``from None``) because its traceback prints inputs.
    """
    try:
        return Settings(_env_file=ENV_FILE)
    except ValidationError as exc:
        lines = []
        for error in exc.errors():
            location = ".".join(str(part) for part in error["loc"])
            name = location.upper() if location else "settings"
            lines.append(f"  - {name}: {error['msg']}")
        message = "Invalid configuration. Fix your .env (see .env.example):\n" + "\n".join(lines)
        raise ConfigError(message) from None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """The one cached Settings instance (also usable as a FastAPI dependency)."""
    return load_settings()
