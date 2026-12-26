"""Provide the config module."""

from pathlib import Path
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Represent Settings."""

    postgres_url: str = ""
    redis_url: str = ""

    whatsapp_access_token: str = ""
    meta_graph_api_version: str = ""
    telegram_bot_token: str = ""
    telegram_account_id: str = Field(default="", alias="VOUCH_TELEGRAM_ACCOUNT_ID")
    whatsapp_secret: str = ""
    telegram_webhook_secret: str = ""

    whatsapp_graph_api_version: str = ""
    whatsapp_phone_number_id: str = ""

    tavily_api_key: str = ""

    abuse_ch_auth_key: str = ""

    virustotal_api_key: str = ""
    urlscan_api_key: str = ""  # urlscan free tier works unauthenticated

    minio_access_key_id: str = Field(default="", alias="MINIO_ACCESS_KEY_ID")
    minio_secret_access_key: str = Field(default="", alias="MINIO_SECRET_ACCESS_KEY")
    minio_bucket_name: str = Field(default="vouch-artifacts", alias="MINIO_BUCKET_NAME")
    minio_endpoint_url: str = Field(default="http://localhost:9000", alias="MINIO_ENDPOINT_URL")

    artifact_min_text_chars: int = Field(default=80, alias="VOUCH_ARTIFACT_MIN_TEXT_CHARS")

    vlm_model: str = Field(default="", alias="VOUCH_VLM_MODEL")
    vlm_base_url: str = Field(default="", alias="VOUCH_VLM_BASE_URL")
    vlm_api_key_env: str = Field(default="not-required", alias="VOUCH_VLM_API_KEY_ENV")

    # LLM provider
    llm_model: str = Field(default="minicpm", alias="VOUCH_LLM_MODEL")
    llm_base_url: str = Field(default="http://127.0.0.1:8080/v1", alias="VOUCH_LLM_BASE_URL")
    llm_api_key_env: str = Field(default="not-required", alias="VOUCH_LLM_API_KEY_ENV")

    # Job queue
    job_queue_stream_key: str = "vouch:jobs"
    job_queue_group_name: str = "vouch-workers"

    notifications_stream_key: str = "vouch:notifications"
    notifications_group_name: str = "notifiers"

    # Worker
    worker_count: int = Field(default=4, alias="VOUCH_WORKER_COUNT")
    recovery_interval: int = 30

    # Logging
    log_level: str = Field(default="INFO", alias="VOUCH_LOG_LEVEL")
    log_dir: str = Field(default="logs", alias="VOUCH_LOG_DIR")

    # Telemetry
    otlp_protocol: str = Field(default="", alias="OTEL_EXPORTER_OTLP_PROTOCOL")
    otel_service_name: str = "vouch.ai"
    pyroscope_server_address: str = "http://localhost:4040"

    obscura_path: Path | None = None

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
    )

    def set(self, key: str, value: Any) -> None:  # noqa: ANN401
        """Implement the set operation."""
        setattr(self, key, value)


settings = Settings()
