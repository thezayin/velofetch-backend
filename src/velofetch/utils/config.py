from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "VeloFetch API"
    app_env: str = "development"
    debug: bool = True
    log_level: str = "INFO"

    # Storage & Limits
    tmp_download_dir: str = "/tmp/velofetch"
    max_file_size_mb: int = 500
    max_playlist_items: int = 50

    # External Services (populated in later phases)
    redis_url: str = "redis://localhost:6379/0"
    r2_endpoint_url: str = ""
    r2_bucket_name: str = ""
    turnstile_secret_key: str = ""
    sentry_dsn: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
