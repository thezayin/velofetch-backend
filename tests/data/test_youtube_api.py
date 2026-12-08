import httpx
import pytest

from velofetch.data.datasources.youtube_api import (
    extract_youtube_video_id,
    fetch_youtube_video_metadata,
    parse_iso8601_duration,
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://youtube.com/watch?v=dQw4w9WgXcQ&t=42s&list=PL123", "dQw4w9WgXcQ"),
        ("https://m.youtube.com/watch?v=abc_123-XYZ", "abc_123-XYZ"),
        ("https://youtu.be/dQw4w9WgXcQ?si=sharetoken", "dQw4w9WgXcQ"),
        ("https://www.youtu.be/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/shorts/dQw4w9WgXcQ?feature=share", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/embed/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/live/dQw4w9WgXcQ?si=123", "dQw4w9WgXcQ"),
        ("  https://youtu.be/dQw4w9WgXcQ  ", "dQw4w9WgXcQ"),
        # Invalid / unsupported URLs
        ("https://www.youtube.com/watch?v=short", None),
        ("https://www.youtube.com/watch", None),
        ("https://www.youtube.com/@mkbhd", None),
        ("https://vimeo.com/123456789", None),
        ("not-a-url", None),
        ("", None),
    ],
)
def test_extract_youtube_video_id(url: str, expected: str | None) -> None:
    assert extract_youtube_video_id(url) == expected


@pytest.mark.parametrize(
    ("duration", "expected"),
    [
        ("PT45S", 45),
        ("PT3M12S", 192),
        ("PT1H2M3S", 3723),
        ("P1DT2H3M4S", 93784),
        ("PT10M", 600),
        ("PT2H", 7200),
        ("PT0S", 0),
        (None, None),
        ("", None),
        ("INVALID", None),
        ("3:12", None),
    ],
)
def test_parse_iso8601_duration(duration: str | None, expected: int | None) -> None:
    assert parse_iso8601_duration(duration) == expected


@pytest.mark.anyio
async def test_fetch_youtube_video_metadata_success(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def fake_get(self: httpx.AsyncClient, url: str, params: dict | None = None) -> httpx.Response:
        captured["url"] = url
        captured["params"] = params
        request = httpx.Request("GET", url, params=params)
        return httpx.Response(
            200,
            request=request,
            json={
                "items": [
                    {
                        "snippet": {
                            "title": "Demo 4K Video",
                            "channelTitle": "VeloFetch Studio",
                            "thumbnails": {
                                "default": {"url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/default.jpg"},
                                "high": {"url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"},
                                "maxres": {"url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/maxresdefault.jpg"},
                            },
                        },
                        "contentDetails": {"duration": "PT4M15S"},
                    }
                ]
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    result = await fetch_youtube_video_metadata("https://youtu.be/dQw4w9WgXcQ", "test-api-key")

    assert captured["url"] == "https://www.googleapis.com/youtube/v3/videos"
    assert captured["params"] == {
        "part": "snippet,contentDetails",
        "id": "dQw4w9WgXcQ",
        "key": "test-api-key",
    }
    assert result == {
        "id": "dQw4w9WgXcQ",
        "title": "Demo 4K Video",
        "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/maxresdefault.jpg",
        "uploader": "VeloFetch Studio",
        "duration": 255,
    }


@pytest.mark.anyio
async def test_fetch_youtube_video_metadata_thumbnail_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get(self: httpx.AsyncClient, url: str, params: dict | None = None) -> httpx.Response:
        request = httpx.Request("GET", url, params=params)
        return httpx.Response(
            200,
            request=request,
            json={
                "items": [
                    {
                        "snippet": {
                            "thumbnails": {
                                "medium": {"url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/mqdefault.jpg"},
                            }
                        },
                        "contentDetails": {},
                    }
                ]
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    result = await fetch_youtube_video_metadata("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "key")
    assert result["title"] == "YouTube Video"
    assert result["thumbnail"] == "https://i.ytimg.com/vi/dQw4w9WgXcQ/mqdefault.jpg"
    assert result["uploader"] is None
    assert result["duration"] is None


@pytest.mark.anyio
async def test_fetch_youtube_video_metadata_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get(self: httpx.AsyncClient, url: str, params: dict | None = None) -> httpx.Response:
        request = httpx.Request("GET", url, params=params)
        return httpx.Response(200, request=request, json={"items": []})

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    with pytest.raises(LookupError, match="not found or is private"):
        await fetch_youtube_video_metadata("https://youtu.be/dQw4w9WgXcQ", "key")


@pytest.mark.anyio
async def test_fetch_youtube_video_metadata_invalid_url() -> None:
    with pytest.raises(ValueError, match="Invalid YouTube video URL"):
        await fetch_youtube_video_metadata("https://example.com/video.mp4", "key")


@pytest.mark.anyio
async def test_fetch_youtube_video_metadata_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get(self: httpx.AsyncClient, url: str, params: dict | None = None) -> httpx.Response:
        request = httpx.Request("GET", url, params=params)
        return httpx.Response(403, request=request, json={"error": {"message": "Quota exceeded"}})

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    with pytest.raises(httpx.HTTPStatusError):
        await fetch_youtube_video_metadata("https://youtu.be/dQw4w9WgXcQ", "bad-key")
