"""Environment settings: connection, paths and logging. Business configuration lives in YAML, see config.py."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from automation_engine.core.errors import ConfigurationError

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """Values from ENGINE_* environment variables, then from .env."""

    model_config = SettingsConfigDict(
        env_prefix="ENGINE_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="forbid",  # a misspelled name in .env fails instead of being ignored
        frozen=True,
        hide_input_in_errors=True,
    )

    db_host: str = "127.0.0.1"
    db_port: int = Field(5439, ge=1, le=65535)
    db_name: str = Field("automation_engine", pattern=r"^[a-z][a-z0-9_]{0,62}$")
    # Optional so that a scheduled run needs only the application password.
    db_admin_password: SecretStr | None = None
    db_owner_password: SecretStr | None = None
    db_app_password: SecretStr | None = None
    db_reader_password: SecretStr | None = None
    db_connect_timeout_seconds: int = Field(5, ge=2, le=60)
    db_statement_timeout_seconds: int = Field(300, ge=1)

    data_dir: Path = PROJECT_ROOT / "data"
    config_dir: Path = PROJECT_ROOT / "config"
    log_dir: Path = PROJECT_ROOT / "logs"
    backup_dir: Path | None = None  # prepared with `engine backup init`
    db_container: str = Field("automation-engine-postgres-1", pattern=r"^[a-z0-9][a-z0-9_.-]+$")  # runs pg_dump
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_retention_days: int = Field(30, ge=1)

    def secret_values(self) -> list[str]:
        """Return every configured secret, so the log formatter can mask them."""
        return [v.get_secret_value() for _, v in self if isinstance(v, SecretStr) and v.get_secret_value()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load the settings once per process."""
    try:
        return Settings()  # type: ignore[call-arg, unused-ignore]
    except ValidationError as error:
        problems = "; ".join(f"ENGINE_{'.'.join(map(str, e['loc'])).upper()}: {e['msg']}" for e in error.errors())
        raise ConfigurationError(f"Invalid settings: {problems}. See .env.example") from None
