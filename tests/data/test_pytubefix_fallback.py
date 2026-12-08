from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from yt_dlp.utils import DownloadError

from velofetch.data.datasources.ytdlp_options import YtDlpClient


def _make_settings(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        proxy_pool=[],
        ytdlp_socket_timeout_seconds=15,
        cookies_file_path=None,
        ytdlp_max_retries=1,
        tmp_download_dir=str(tmp_path),
    )


def _failing_ydl_cm(message: str) -> MagicMock:
    instance = MagicMock()
    instance.extract_info.side_effect = DownloadError(message)
    cm = MagicMock()
    cm.__enter__.return_value = instance
    cm.__exit__.return_value = False
    return cm


def test_youtube_download_falls_back_to_pytubefix_on_ytdlp_error(tmp_path: Path) -> None:
    client = YtDlpClient(_make_settings(tmp_path))  # type: ignore[arg-type]
    expected_file = tmp_path / "job_yt_1.mp4"

    class _FakeStream:
        subtype = "mp4"

        def download(self, output_path: str, filename: str) -> str:
            out = Path(output_path) / filename
            out.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
            return str(out)

    class _FakeStreams:
        def filter(self, **kwargs):
            return self

        def order_by(self, field: str):
            return self

        def desc(self):
            return self

        def first(self):
            return _FakeStream()

        def get_audio_only(self):
            return _FakeStream()

    class _FakeYouTube:
        def __init__(self, url: str, **kwargs) -> None:
            self.kwargs = kwargs
            self.title = "Fallback YouTube Video"
            self.streams = _FakeStreams()

    with (
        patch(
            "velofetch.data.datasources.ytdlp_options.yt_dlp.YoutubeDL",
            return_value=_failing_ydl_cm("Bot check"),
        ),
        patch("velofetch.data.datasources.pytubefix_client.YouTube", _FakeYouTube),
    ):
        final_path, title = client.download_with_retry(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            {
                "format": "bestvideo+bestaudio/best",
                "outtmpl": str(tmp_path / "job_yt_1.%(ext)s"),
            },
        )

    assert final_path == str(expected_file)
    assert expected_file.exists()
    assert title == "Fallback YouTube Video"


def test_non_youtube_download_does_not_invoke_pytubefix(tmp_path: Path) -> None:
    client = YtDlpClient(_make_settings(tmp_path))  # type: ignore[arg-type]

    with (
        patch(
            "velofetch.data.datasources.ytdlp_options.yt_dlp.YoutubeDL",
            return_value=_failing_ydl_cm("TikTok 403"),
        ),
        patch("velofetch.data.datasources.pytubefix_client.YouTube") as mock_yt,
    ):
        with pytest.raises(DownloadError):
            client.download_with_retry(
                "https://www.tiktok.com/@user/video/1234567890",
                {
                    "format": "best",
                    "outtmpl": str(tmp_path / "job_tt_1.%(ext)s"),
                },
            )
        mock_yt.assert_not_called()
