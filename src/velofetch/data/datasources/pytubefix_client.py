import os
from typing import Any

from pytubefix import YouTube

from velofetch.domain.entities.errors import ExtractionError
from velofetch.utils.logger import get_logger

log = get_logger(__name__)


def _build_proxies(proxy_url: str | None) -> dict[str, str] | None:
    if not proxy_url:
        return None
    return {"http": proxy_url, "https": proxy_url}


def download_youtube_with_pytubefix(
    url: str,
    *,
    format_id: str = "best",
    outtmpl: str,
    proxy: str | None = None,
) -> tuple[str, str]:
    """Fallback YouTube stream downloader using pytubefix when yt-dlp fails."""
    proxies = _build_proxies(proxy)
    yt = YouTube(url, proxies=proxies) if proxies else YouTube(url)

    is_audio_only = "audio" in format_id.lower() and "video" not in format_id.lower()
    if is_audio_only:
        stream: Any = yt.streams.get_audio_only()
    else:
        stream = (
            yt.streams.filter(progressive=True, file_extension="mp4")
            .order_by("resolution")
            .desc()
            .first()
        )
        if stream is None:
            stream = yt.streams.get_highest_resolution()

    if stream is None:
        raise ExtractionError("No downloadable YouTube streams found via fallback.")

    out_dir = os.path.dirname(outtmpl) or "/tmp/velofetch"
    os.makedirs(out_dir, exist_ok=True)
    base_name = os.path.basename(outtmpl).replace(".%(ext)s", "")
    ext = getattr(stream, "subtype", None) or ("m4a" if is_audio_only else "mp4")
    filename = f"{base_name}.{ext}"

    downloaded_path = stream.download(output_path=out_dir, filename=filename)
    title = str(getattr(yt, "title", None) or "velofetch_video")
    log.info("pytubefix_fallback_success", url=url, filename=filename)
    return str(downloaded_path), title
