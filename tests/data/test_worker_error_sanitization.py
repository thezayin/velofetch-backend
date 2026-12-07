from velofetch.data.datasources.worker import _strip_ansi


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
