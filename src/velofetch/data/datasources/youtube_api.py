import re
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

YOUTUBE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{11}$")
ISO_DURATION_PATTERN = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)


def extract_youtube_video_id(url: str) -> str | None:
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()

    if host in {"youtu.be", "www.youtu.be"}:
        candidate = parsed.path.lstrip("/").split("/")[0]
        return candidate if YOUTUBE_ID_PATTERN.match(candidate) else None

    if host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        if parsed.path == "/watch":
            candidate = parse_qs(parsed.query).get("v", [None])[0]
            return candidate if candidate and YOUTUBE_ID_PATTERN.match(candidate) else None
        for prefix in ("/shorts/", "/embed/", "/live/"):
            if parsed.path.startswith(prefix):
                candidate = parsed.path[len(prefix) :].split("/")[0]
                return candidate if YOUTUBE_ID_PATTERN.match(candidate) else None

    return None


def parse_iso8601_duration(duration: str | None) -> int | None:
    if not duration:
        return None
    match = ISO_DURATION_PATTERN.match(duration)
    if not match:
        return None
    days = int(match.group("days") or 0)
    hours = int(match.group("hours") or 0)
    minutes = int(match.group("minutes") or 0)
    seconds = int(match.group("seconds") or 0)
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


async def fetch_youtube_video_metadata(video_url: str, api_key: str) -> dict[str, Any]:
    video_id = extract_youtube_video_id(video_url)
    if not video_id:
        raise ValueError("Invalid YouTube video URL.")

    params = {
        "part": "snippet,contentDetails",
        "id": video_id,
        "key": api_key,
    }
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get("https://www.googleapis.com/youtube/v3/videos", params=params)
        resp.raise_for_status()
        payload = resp.json()

    items = payload.get("items") or []
    if not items:
        raise LookupError("YouTube video not found or is private.")

    snippet = items[0].get("snippet") or {}
    content_details = items[0].get("contentDetails") or {}
    thumbnails = snippet.get("thumbnails") or {}
    best_thumb = (
        thumbnails.get("maxres")
        or thumbnails.get("standard")
        or thumbnails.get("high")
        or thumbnails.get("medium")
        or thumbnails.get("default")
        or {}
    )

    return {
        "id": video_id,
        "title": snippet.get("title") or "YouTube Video",
        "webpage_url": f"https://www.youtube.com/watch?v={video_id}",
        "thumbnail": best_thumb.get("url"),
        "uploader": snippet.get("channelTitle"),
        "duration": parse_iso8601_duration(content_details.get("duration")),
    }
