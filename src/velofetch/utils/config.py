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

    # Redis & Security
    redis_url: str = "redis://localhost:6379/0"
    turnstile_secret_key: str = ""
    sentry_dsn: str = ""

    # Cloudflare R2 (leave empty in local dev to use local fallback)
    r2_endpoint_url: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket_name: str = "velofetch-temp"
    r2_presigned_ttl_seconds: int = 900

    # Network Resilience (Proxy Pool, Optional Cookie Jar & Retries)
    proxy_urls_csv: str = ""  # Comma-separated HTTP/SOCKS5 proxies, e.g. "http://user:pass@host:port"
    cookies_file_path: str = ""  # Optional Netscape cookies.txt path for authenticated sessions
    ytdlp_max_retries: int = 3
    ytdlp_socket_timeout_seconds: int = 20

    @property
    def proxy_pool(self) -> list[str]:
        return [p.strip() for p in self.proxy_urls_csv.split(",") if p.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
