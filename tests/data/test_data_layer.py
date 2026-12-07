import pytest

from velofetch.domain.entities.errors import UnsafeUrlError
from velofetch.domain.entities.media import Platform
from velofetch.utils.url_security import (
    detect_platform,
    extract_clean_url,
    validate_public_url,
)


def test_extract_clean_url_from_messy_share_text() -> None:
    messy = "Check out this crazy clip! https://vm.tiktok.com/ZGe9abc12/ 😂🔥"
    assert extract_clean_url(messy) == "https://vm.tiktok.com/ZGe9abc12/"


def test_detect_platform() -> None:
    assert (
        detect_platform("https://www.tiktok.com/@creator/video/123") == Platform.TIKTOK
    )
    assert detect_platform("https://www.instagram.com/reel/abc/") == Platform.INSTAGRAM
    assert detect_platform("https://youtu.be/dQw4w9WgXcQ") == Platform.YOUTUBE
    assert detect_platform("https://example.com/blog/post") == Platform.GENERIC


@pytest.mark.asyncio
async def test_validate_public_url_blocks_ssrf_targets() -> None:
    for dangerous in [
        "http://127.0.0.1:8000/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://localhost:6379",
        "ftp://example.com/file.mp4",
    ]:
        with pytest.raises(UnsafeUrlError):
            await validate_public_url(dangerous)
