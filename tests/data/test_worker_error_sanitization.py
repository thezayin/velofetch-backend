from velofetch.data.datasources.worker import _format_user_error, _strip_ansi


def test_strip_ansi_removes_ytdlp_color_codes() -> None:
    raw_error = (
        "\x1b[0;31mERROR:\x1b[0m [youtube] dQw4w9WgXcQ: "
        "\x1b[1;33mVideo unavailable\x1b[0m. This video is private."
    )
    cleaned = _strip_ansi(raw_error)
    assert (
        cleaned
        == "ERROR: [youtube] dQw4w9WgXcQ: Video unavailable. This video is private."
    )
    assert "\x1b" not in cleaned


def test_strip_ansi_preserves_plain_text() -> None:
    plain = "HTTP Error 429: Too Many Requests"
    assert _strip_ansi(plain) == plain


def test_format_user_error_maps_youtube_unavailable_format() -> None:
    raw = (
        "\x1b[0;31mERROR:\x1b[0m [youtube] 6J4UetZWWuM: "
        "Requested format is not available. Use --list-formats for a list of available formats"
    )
    msg = _format_user_error(raw, platform="youtube")
    assert msg == (
        "Direct download is currently unavailable for this YouTube video "
        "on our cloud server."
    )


def test_format_user_error_preserves_other_sanitized_errors() -> None:
    raw = "\x1b[0;31mERROR:\x1b[0m HTTP Error 429: Too Many Requests"
    assert _format_user_error(raw, platform="tiktok") == "ERROR: HTTP Error 429: Too Many Requests"


def test_format_user_error_maps_youtube_player_response_failure() -> None:
    raw = (
        "ERROR: [youtube] 6J4UetZWWuM: Failed to extract any player response; "
        "please report this issue on https://github.com/yt-dlp/yt-dlp/issues"
    )
    msg = _format_user_error(raw, platform="youtube")
    assert msg == (
        "Direct download is currently unavailable for this YouTube video "
        "on our cloud server."
    )
