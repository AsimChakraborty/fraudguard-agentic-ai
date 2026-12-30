from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Application settings loaded from environment variables and `.env`.

    This is the single source of truth for configuration; secrets are never
    hardcoded and `.env` is excluded from version control.
    """

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    log_level: str = "INFO"
    log_dir: str = "logs"
    log_to_file: bool = True
    log_max_bytes: int = 10_485_760
    log_backup_count: int = 5

    database_url: str = "postgresql+psycopg://fraudguard:fraudguard@localhost:5432/fraudguard"
    rabbitmq_url: str = "amqp://fraudguard:fraudguard@localhost:5672/"
    rabbitmq_management_url: str = "http://localhost:15672"

    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    groq_timeout_seconds: float = 20.0
    groq_max_attempts: int = 3

    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str = ""
    qdrant_collection: str = "fraudguard_policies"
    qdrant_timeout_seconds: float = 5.0

    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"

    model_artifact_path: str = "model/LightGBM_gridsearch_model.joblib"
    model_version: str = "1.0"
    threshold_version: str = "v1"

    jwt_secret: str = "change-me-in-local-env-at-least-32-bytes"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60

    rate_limit_per_minute: int = 120
    max_request_body_bytes: int = 65_536

    max_delivery_attempts: int = 3
    retry_backoff_ms: int = 1_000

    agent_max_steps: int = 12
    agent_timeout_seconds: float = 60.0
    agent_tool_timeout_seconds: float = 5.0
    agent_history_limit: int = 25

    @property
    def model_artifact_full_path(self) -> Path:
        """Resolve the model artifact path relative to the project root."""
        path = Path(self.model_artifact_path)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def log_dir_full_path(self) -> Path:
        """Resolve the log directory path relative to the project root."""
        path = Path(self.log_dir)
        return path if path.is_absolute() else PROJECT_ROOT / path


@lru_cache
def get_settings() -> Settings:
    """Return the cached settings instance for the current process."""
    return Settings()
