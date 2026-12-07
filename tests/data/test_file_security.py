import os
import time
from pathlib import Path

import pytest

from velofetch.domain.entities.errors import ExtractionError
from velofetch.utils.file_security import (
    cleanup_orphaned_tmp_files,
    verify_media_magic_bytes,
)


def test_verify_media_magic_bytes_accepts_valid_mp4(tmp_path: Path) -> None:
    mp4_file = tmp_path / "sample.mp4"
    mp4_file.write_bytes(b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2mp41")
    verify_media_magic_bytes(str(mp4_file))


def test_verify_media_magic_bytes_blocks_executables(tmp_path: Path) -> None:
    fake_mp4 = tmp_path / "malware.mp4"
    fake_mp4.write_bytes(b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 24)
    with pytest.raises(ExtractionError, match="Security violation"):
        verify_media_magic_bytes(str(fake_mp4))


def test_cleanup_orphaned_tmp_files(tmp_path: Path) -> None:
    old_file = tmp_path / "old.mp4"
    new_file = tmp_path / "new.mp4"
    old_file.write_bytes(b"data")
    new_file.write_bytes(b"data")

    past = time.time() - 1200
    os.utime(old_file, (past, past))

    removed = cleanup_orphaned_tmp_files(str(tmp_path), max_age_seconds=900)
    assert removed == 1
    assert not old_file.exists()
    assert new_file.exists()
