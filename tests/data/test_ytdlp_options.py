from pathlib import Path

from velofetch.data.datasources.ytdlp_options import ProxyRotator, YtDlpClient
from velofetch.utils.config import Settings


def test_proxy_rotator_cycles_round_robin() -> None:
    rotator = ProxyRotator(["http://p1:8000", "http://p2:8000"])
    assert rotator.next_proxy() == "http://p1:8000"
    assert rotator.next_proxy() == "http://p2:8000"
    assert rotator.next_proxy() == "http://p1:8000"


def test_ytdlp_client_builds_proxy_and_cookie_options(tmp_path: Path) -> None:
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n")

    settings = Settings(
        proxy_urls_csv="http://proxy-a:8080, http://proxy-b:8080",
        cookies_file_path=str(cookie_file),
    )
    client = YtDlpClient(settings)

    opts_1 = client.build_options({"skip_download": True})
    opts_2 = client.build_options()

    assert opts_1["proxy"] == "http://proxy-a:8080"
    assert opts_1["cookiefile"] == "/tmp/velofetch-youtube-cookies.txt"
    assert Path(opts_1["cookiefile"]).read_text() == "# Netscape HTTP Cookie File\n"
    assert opts_1["skip_download"] is True
    assert opts_2["proxy"] == "http://proxy-b:8080"
