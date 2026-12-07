import os
import time

from velofetch.domain.entities.errors import ExtractionError
from velofetch.utils.logger import get_logger

log = get_logger(__name__)


def verify_media_magic_bytes(file_path: str) -> None:
    """Inspect binary file headers to ensure file is valid video/audio, never an executable."""
    if not os.path.exists(file_path) or os.path.getsize(file_path) < 16:
        raise ExtractionError("Downloaded file is empty or missing.")

    with open(file_path, "rb") as f:
        header = f.read(32)

    if header.startswith(
        (b"MZ", b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"#!")
    ):
        log.critical("malicious_executable_blocked", file_path=file_path)
        raise ExtractionError("Security violation: non-media binary detected.")

    is_mp4_or_m4a = header[4:8] == b"ftyp"
    is_webm_or_mkv = header.startswith(b"\x1a\x45\xdf\xa3")
    is_mp3 = header.startswith(b"ID3") or (
        header[0] == 0xFF and (header[1] & 0xE0) == 0xE0
    )
    is_ogg = header.startswith(b"OggS")
    is_avi_or_wav = header.startswith(b"RIFF") and header[8:12] in {b"AVI ", b"WAVE"}

    if not (is_mp4_or_m4a or is_webm_or_mkv or is_mp3 or is_ogg or is_avi_or_wav):
        log.warning(
            "invalid_media_header", file_path=file_path, header_hex=header[:12].hex()
        )
        raise ExtractionError("Downloaded file failed media integrity verification.")


def cleanup_orphaned_tmp_files(tmp_dir: str, max_age_seconds: int = 900) -> int:
    """Delete files in tmp_dir older than max_age_seconds to prevent disk exhaustion."""
    if not os.path.isdir(tmp_dir):
        return 0

    now = time.time()
    removed = 0
    for entry in os.scandir(tmp_dir):
        if not entry.is_file():
            continue
        try:
            if (now - entry.stat().st_mtime) > max_age_seconds:
                os.remove(entry.path)
                removed += 1
        except OSError as exc:
            log.warning("tmp_cleanup_file_error", path=entry.path, error=str(exc))

    if removed > 0:
        log.info("tmp_orphans_cleaned", removed_count=removed)
    return removed
