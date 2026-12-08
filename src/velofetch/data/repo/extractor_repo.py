import asyncio
from typing import Any

from velofetch.data.datasources.youtube_api import (
    extract_youtube_video_id,
    fetch_youtube_video_metadata,
)
from velofetch.data.datasources.ytdlp_options import YtDlpClient
from velofetch.domain.entities.errors import ExtractionError
from velofetch.domain.entities.media import (
    MediaFormat,
    MediaItem,
    PageScanResult,
    Platform,
)
from velofetch.domain.repo.interfaces import MediaExtractorRepository
from velofetch.utils.config import Settings
from velofetch.utils.logger import get_logger
from velofetch.utils.url_security import detect_platform, validate_public_url

log = get_logger(__name__)


class YtDlpExtractorRepositoryImpl(MediaExtractorRepository):
    def __init__(self, settings: Settings, client: YtDlpClient | None = None) -> None:
        self._settings = settings
        self._client = client or YtDlpClient(settings)

    async def inspect_url(self, url: str) -> PageScanResult:
        safe_url = await validate_public_url(url)
        platform = detect_platform(safe_url)

        if (
            platform == Platform.YOUTUBE
            and self._settings.youtube_api_key
            and extract_youtube_video_id(safe_url)
        ):
            try:
                yt_meta = await fetch_youtube_video_metadata(
                    safe_url, self._settings.youtube_api_key
                )
                item = MediaItem(
                    id=yt_meta["id"],
                    title=yt_meta["title"],
                    source_url=yt_meta["webpage_url"],
                    platform=Platform.YOUTUBE,
                    thumbnail_url=yt_meta.get("thumbnail"),
                    author=yt_meta.get("uploader"),
                    duration_seconds=yt_meta.get("duration"),
                    formats=self._default_formats(Platform.YOUTUBE),
                )
                return PageScanResult(
                    source_url=yt_meta["webpage_url"],
                    platform=Platform.YOUTUBE,
                    is_multi_video=False,
                    items=(item,),
                )
            except Exception as exc:
                log.warning("youtube_data_api_inspect_failed", error=str(exc))
                raise ExtractionError(
                    "Could not retrieve video metadata from YouTube."
                ) from exc

        is_single_video_with_mix = "watch?v=" in safe_url and "list=RD" in safe_url
        extra_opts: dict[str, Any] = {
            "extract_flat": "in_playlist",
            "noplaylist": is_single_video_with_mix,
            "playlistend": self._settings.max_playlist_items,
            "skip_download": True,
        }

        try:
            info = await asyncio.to_thread(
                self._client.extract_info_with_retry,
                safe_url,
                download=False,
                extra_opts=extra_opts,
            )
        except Exception as exc:
            log.warning(
                "yt_dlp_inspect_failed", platform=platform.value, error=str(exc)
            )
            raise ExtractionError(
                "Could not extract video information from this link."
            ) from exc

        if not info:
            raise ExtractionError("No playable video streams found at this URL.")

        if "entries" in info and info["entries"] is not None:
            items = tuple(
                self._map_entry_to_item(entry, safe_url, platform)
                for entry in info["entries"]
                if entry
            )
            if not items:
                raise ExtractionError("No videos found on this page.")
            return PageScanResult(
                source_url=safe_url,
                platform=platform,
                is_multi_video=len(items) > 1,
                items=items,
            )

        single_item = self._map_single_to_item(info, safe_url, platform)
        return PageScanResult(
            source_url=safe_url,
            platform=platform,
            is_multi_video=False,
            items=(single_item,),
        )

    def _map_entry_to_item(
        self, entry: dict[str, Any], fallback_url: str, platform: Platform
    ) -> MediaItem:
        entry_url = str(entry.get("url") or entry.get("webpage_url") or fallback_url)
        return MediaItem(
            id=str(entry.get("id") or "item"),
            title=str(entry.get("title") or "Untitled Video"),
            source_url=entry_url,
            platform=platform,
            thumbnail_url=entry.get("thumbnail"),
            author=entry.get("uploader") or entry.get("channel"),
            duration_seconds=int(entry["duration"]) if entry.get("duration") else None,
            formats=self._default_formats(platform),
        )

    def _map_single_to_item(
        self, info: dict[str, Any], source_url: str, platform: Platform
    ) -> MediaItem:
        raw_formats = info.get("formats") or []
        parsed_formats: list[MediaFormat] = []

        for fmt in raw_formats:
            vcodec = fmt.get("vcodec", "none")
            acodec = fmt.get("acodec", "none")
            if vcodec == "none" and acodec == "none":
                continue

            height = fmt.get("height")
            ext = str(fmt.get("ext") or "mp4")
            has_video = vcodec != "none"
            has_audio = acodec != "none"

            if has_video and height:
                label = f"{height}p HD"
                if platform in {Platform.TIKTOK, Platform.INSTAGRAM}:
                    label += " (No Watermark)"
            elif not has_video and has_audio:
                label = f"Audio Only ({ext.upper()})"
            else:
                label = str(fmt.get("format_note") or ext.upper())

            parsed_formats.append(
                MediaFormat(
                    format_id=str(fmt.get("format_id", "best")),
                    quality_label=label,
                    ext=ext,
                    has_video=has_video,
                    has_audio=has_audio,
                    is_watermark_free=platform in {Platform.TIKTOK, Platform.INSTAGRAM},
                    filesize_bytes=fmt.get("filesize") or fmt.get("filesize_approx"),
                )
            )

        formats = (
            tuple(parsed_formats[-6:])
            if parsed_formats
            else self._default_formats(platform)
        )
        return MediaItem(
            id=str(info.get("id") or "video"),
            title=str(info.get("title") or "Video"),
            source_url=str(info.get("webpage_url") or source_url),
            platform=platform,
            thumbnail_url=info.get("thumbnail"),
            author=info.get("uploader") or info.get("channel"),
            duration_seconds=int(info["duration"]) if info.get("duration") else None,
            formats=formats,
        )

    @staticmethod
    def _default_formats(platform: Platform) -> tuple[MediaFormat, ...]:
        wm_free = platform in {Platform.TIKTOK, Platform.INSTAGRAM}
        suffix = " (No Watermark)" if wm_free else ""
        return (
            MediaFormat(
                format_id="bestvideo+bestaudio/best",
                quality_label=f"Best HD{suffix}",
                ext="mp4",
                has_video=True,
                has_audio=True,
                is_watermark_free=wm_free,
            ),
            MediaFormat(
                format_id="bestaudio/best",
                quality_label="Audio Only (MP3)",
                ext="mp3",
                has_video=False,
                has_audio=True,
                is_watermark_free=wm_free,
            ),
        )
