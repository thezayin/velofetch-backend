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
    tmp_cleanup_max_age_seconds: int = 900  # 15 minutes
    worker_max_concurrent_jobs: int = 4
    worker_metrics_port: int = 9101

    # Redis & Security
    redis_url: str = "redis://localhost:6379/0"
    turnstile_secret_key: str = ""
    admin_api_key: str = ""
    rate_limit_inspect_per_minute: int = 20
    rate_limit_download_per_minute: int = 10
    rate_limit_batch_per_minute: int = 5
    sentry_dsn: str = ""

    # Cloudflare R2 (leave empty in local dev to use local fallback)
    r2_endpoint_url: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket_name: str = "velofetch-temp"
    r2_region_name: str = "eu-west-2"
    r2_presigned_ttl_seconds: int = 900

    # Network Resilience (Proxy Pool, Optional Cookie Jar & Retries)
    proxy_urls_csv: str = ""
    cookies_file_path: str = ""
    ytdlp_max_retries: int = 3
    ytdlp_socket_timeout_seconds: int = 20

    # Firebase Firestore & Email Alerts (optional in local dev)
    firebase_credentials_path: str = ""
    firebase_project_id: str = ""
    resend_api_key: str = ""
    youtube_api_key: str = ""
    youtube_po_token: str = ""
    youtube_visitor_data: str = ""
    youtube_player_clients: str = "mweb,tv"
    admin_alert_email: str = ""

    cors_origins_csv: str = "https://velofetch.app"

    @property
    def proxy_pool(self) -> list[str]:
        return [p.strip() for p in self.proxy_urls_csv.split(",") if p.strip()]

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.cors_origins_csv.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
