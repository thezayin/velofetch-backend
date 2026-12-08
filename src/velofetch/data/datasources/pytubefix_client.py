import os
from typing import Any

from pytubefix import YouTube

from velofetch.domain.entities.errors import ExtractionError
from velofetch.utils.logger import get_logger

log = get_logger(__name__)

_CLIENT_CANDIDATES = ("WEB", "ANDROID_VR", "IOS")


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
    po_token: str | None = None,
    visitor_data: str | None = None,
) -> tuple[str, str]:
    """Fallback YouTube stream downloader cycling through pytubefix clients."""
    proxies = _build_proxies(proxy)
    is_audio_only = "audio" in format_id.lower() and "video" not in format_id.lower()
    last_error: Exception | None = None

    for client_name in _CLIENT_CANDIDATES:
        try:
            kwargs: dict[str, Any] = {"client": client_name}
            if proxies:
                kwargs["proxies"] = proxies
            if client_name == "WEB" and po_token and visitor_data:
                kwargs["use_po_token"] = True
                kwargs["po_token_verifier"] = lambda: (visitor_data, po_token)

            yt = YouTube(url, **kwargs)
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
                continue

            out_dir = os.path.dirname(outtmpl) or "/tmp/velofetch"
            os.makedirs(out_dir, exist_ok=True)
            base_name = os.path.basename(outtmpl).replace(".%(ext)s", "")
            ext = getattr(stream, "subtype", None) or ("m4a" if is_audio_only else "mp4")
            filename = f"{base_name}.{ext}"

            downloaded_path = stream.download(output_path=out_dir, filename=filename)
            title = str(getattr(yt, "title", None) or "velofetch_video")
            log.info(
                "pytubefix_fallback_success",
                url=url,
                client=client_name,
                filename=filename,
            )
            return str(downloaded_path), title
        except Exception as exc:
            last_error = exc
            log.warning(
                "pytubefix_client_attempt_failed",
                url=url,
                client=client_name,
                error=str(exc),
            )

    raise ExtractionError(
        f"YouTube stream download blocked on server ({last_error or 'no streams'})."
    )
