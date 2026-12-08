import itertools
import os
import shutil
import threading
from typing import Any

import yt_dlp
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)
from yt_dlp.utils import DownloadError

from velofetch.data.datasources.pytubefix_client import (
    download_youtube_with_pytubefix,
)
from velofetch.domain.entities.media import Platform
from velofetch.utils.config import Settings
from velofetch.utils.logger import get_logger
from velofetch.utils.url_security import detect_platform

log = get_logger(__name__)


class ProxyRotator:
    """Thread-safe round-robin proxy selector."""

    def __init__(self, proxies: list[str]) -> None:
        self._proxies = list(proxies)
        self._cycle = itertools.cycle(self._proxies) if self._proxies else None
        self._lock = threading.Lock()

    def next_proxy(self) -> str | None:
        if not self._cycle:
            return None
        with self._lock:
            return next(self._cycle)


class YtDlpClient:
    """Centralized yt-dlp runner with proxy rotation, cookie support, and tenacity retries."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._rotator = ProxyRotator(settings.proxy_pool)

    def build_options(self, extra_opts: dict[str, Any] | None = None) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "socket_timeout": self._settings.ytdlp_socket_timeout_seconds,
            "retries": 2,
            "noplaylist": True,
        }

        proxy = self._rotator.next_proxy()
        if proxy:
            opts["proxy"] = proxy

        cookie_path = self._settings.cookies_file_path
        if cookie_path and os.path.isfile(cookie_path):
            writable_cookie_path = "/tmp/velofetch-youtube-cookies.txt"
            shutil.copyfile(cookie_path, writable_cookie_path)
            opts["cookiefile"] = writable_cookie_path

        if extra_opts:
            opts.update(extra_opts)
        return opts

    def extract_info_with_retry(
        self,
        url: str,
        *,
        download: bool,
        extra_opts: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        max_attempts = max(1, self._settings.ytdlp_max_retries)

        @retry(
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential(multiplier=1, min=1, max=8),
            retry=retry_if_exception_type(DownloadError),
            reraise=True,
        )
        def _attempt() -> dict[str, Any]:
            opts = self.build_options(extra_opts)
            with yt_dlp.YoutubeDL(opts) as ydl:
                result = ydl.extract_info(url, download=download)
                return dict(result) if result else {}

        return _attempt()

    def download_with_retry(
        self,
        url: str,
        extra_opts: dict[str, Any],
    ) -> tuple[str, str]:
        max_attempts = max(1, self._settings.ytdlp_max_retries)

        @retry(
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential(multiplier=1, min=1, max=8),
            retry=retry_if_exception_type(DownloadError),
            reraise=True,
        )
        def _attempt() -> tuple[str, str]:
            opts = self.build_options(extra_opts)
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                title = (
                    str(info.get("title") or "velofetch_video")
                    if info
                    else "velofetch_video"
                )
                prepared = ydl.prepare_filename(info)
                merged = os.path.splitext(prepared)[0] + ".mp4"
                final_path = merged if os.path.exists(merged) else prepared
                return final_path, title

        try:
            return _attempt()
        except DownloadError as exc:
            if detect_platform(url) != Platform.YOUTUBE:
                raise
            log.warning(
                "yt_dlp_youtube_failed_trying_pytubefix",
                url=url,
                error=str(exc),
            )
            return download_youtube_with_pytubefix(
                url,
                format_id=str(extra_opts.get("format") or "best"),
                outtmpl=str(extra_opts.get("outtmpl") or "/tmp/velofetch/fallback.%(ext)s"),
                proxy=self._rotator.next_proxy(),
            )
