import zipfile
from pathlib import Path

from velofetch.data.datasources.worker import build_zip_archive


def test_build_zip_archive_deduplicates_names(tmp_path: Path) -> None:
    vid1 = tmp_path / "1.mp4"
    vid2 = tmp_path / "2.mp4"
    vid1.write_bytes(b"video-one")
    vid2.write_bytes(b"video-two")

    zip_out = tmp_path / "bundle.zip"
    build_zip_archive(
        str(zip_out),
        [(str(vid1), "Clip.mp4"), (str(vid2), "Clip.mp4")],
    )

    with zipfile.ZipFile(zip_out, "r") as zf:
        assert sorted(zf.namelist()) == ["Clip.mp4", "Clip_2.mp4"]
