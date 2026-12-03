"""Settings loaded from environment variables (and `.env` during local development).

Secrets are SecretStr so they never appear in logs, reprs or error messages.
Connection details are kept as separate parts (host, port, user...) instead of URLs so that
passwords with special characters need no escaping.
"""

from functools import lru_cache
from typing import Any

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigError(RuntimeError):
    """A required setting is missing."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", populate_by_name=True
    )

    env: str = Field(default="dev", alias="QC_ENV")

    # Database location
    db_host: str = Field(default="127.0.0.1", alias="QC_DB_HOST")
    db_port: int = Field(default=5433, alias="QC_DB_PORT")
    db_name: str = Field(default="querycast", alias="QC_DB_NAME")

    # Admin role: owns the benchmark data. Only data-generation tooling uses it.
    db_admin_user: str = Field(default="querycast", alias="POSTGRES_USER")
    db_admin_password: SecretStr | None = Field(default=None, alias="POSTGRES_PASSWORD")

    # Read-only role: everything the product does against a target database goes through this.
    db_reader_user: str = Field(default="querycast_reader", alias="QC_READER_USER")
    db_reader_password: SecretStr | None = Field(default=None, alias="QC_READER_PASSWORD")
    reader_statement_timeout_ms: int = Field(default=5000, alias="QC_READER_STATEMENT_TIMEOUT_MS")

    # Prediction service
    models_dir: str = Field(default="artifacts/models", alias="QC_MODELS_DIR")
    # Fingerprint of the server the API is deployed against (`querycast-data fingerprint`).
    # Compared with the model's training hardware: latency labels only hold on that hardware.
    hardware_id: str | None = Field(default=None, alias="QC_HARDWARE_ID")
    explain_timeout_ms: int = Field(default=2000, alias="QC_EXPLAIN_TIMEOUT_MS")
    pool_size: int = Field(default=4, alias="QC_POOL_SIZE")  # also caps concurrent EXPLAINs
    pool_timeout_s: float = Field(default=3.0, alias="QC_POOL_TIMEOUT_S")
    rate_limit_per_min: int = Field(default=30, alias="QC_RATE_LIMIT_PER_MIN")  # per client IP

    # LLM (Groq). The key's env var is named COFFEE by project convention.
    llm_api_key: SecretStr | None = Field(default=None, alias="COFFEE")
    llm_model: str | None = Field(default=None, alias="LLM_MODEL")

    def _base_conninfo(self) -> dict[str, Any]:
        return {
            "host": self.db_host,
            "port": self.db_port,
            "dbname": self.db_name,
            "connect_timeout": 5,
            "application_name": "querycast",
        }

    def admin_conninfo(self) -> dict[str, Any]:
        if self.db_admin_password is None:
            raise ConfigError("POSTGRES_PASSWORD is not set")
        return {
            **self._base_conninfo(),
            "user": self.db_admin_user,
            "password": self.db_admin_password.get_secret_value(),
        }

    def reader_conninfo(self) -> dict[str, Any]:
        if self.db_reader_password is None:
            raise ConfigError("QC_READER_PASSWORD is not set")
        # Enforced per session on top of the role defaults set in the database (defense in depth).
        options = (
            f"-c statement_timeout={self.reader_statement_timeout_ms} "
            "-c default_transaction_read_only=on"
        )
        return {
            **self._base_conninfo(),
            "user": self.db_reader_user,
            "password": self.db_reader_password.get_secret_value(),
            "options": options,
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()
