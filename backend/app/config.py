"""Configuration settings for SafePay."""
import json
from typing import List, Union

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings.

    Defaults let the API run locally with zero setup (SQLite). Docker
    Compose overrides DATABASE_URL to point at PostgreSQL.
    """

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=True, extra="ignore")

    API_V1_PREFIX: str = "/api/v1"
    PROJECT_NAME: str = "SafePay Fraud Detection API"
    VERSION: str = "1.0.0"

    DATABASE_URL: str = "sqlite:///./safepay.db"

    MODEL_PATH: str = "models/fraud_detector.pkl"
    FEATURE_METADATA_PATH: str = "models/feature_metadata.json"

    FEATURE_STORE_ENABLED: bool = True

    # --- Streaming scoring (app/streaming, app/api/stream.py) ---
    # Probability at or above which a streamed event becomes an alert.
    STREAM_ALERT_THRESHOLD: float = 0.5
    # Optional Redis Streams transport; empty keeps the in-process queue.
    REDIS_URL: str = ""

    LOG_LEVEL: str = "INFO"

    # --- Scaling knobs (see docs/SCALING.md) ---
    # PostgreSQL connection pool, per process. Total connections across
    # the fleet = workers x (DB_POOL_SIZE + DB_MAX_OVERFLOW); keep that
    # under Postgres max_connections or front it with PgBouncer.
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_TIMEOUT: int = 30
    DB_POOL_RECYCLE: int = 1800
    # Per-client-IP token bucket. 0 disables. In-memory per process:
    # behind multiple replicas, enforce the global limit at the
    # gateway/Redis layer as well (docs/SCALING.md).
    RATE_LIMIT_PER_MINUTE: int = 300
    RATE_LIMIT_BURST: int = 60
    # Warm the model once at startup instead of on first request.
    WARM_MODEL_ON_STARTUP: bool = True

    CORS_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://localhost:8000",
        # GitHub Pages live demo (docs/) calling a deployed API.
        "https://amlakbekaluachule.github.io",
    ]

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: Union[str, List[str]]) -> List[str]:
        """Accept a JSON list or the comma-separated form the docs describe."""
        if isinstance(value, str):
            value = value.strip()
            if value.startswith("["):
                return json.loads(value)
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value


settings = Settings()
