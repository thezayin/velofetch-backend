import asyncio
import json
import os
import re
import time
import zipfile
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from redis.asyncio import Redis

from velofetch.data.datasources.ytdlp_options import YtDlpClient
from velofetch.data.repo.storage_repo import R2MediaStorageRepositoryImpl
from velofetch.domain.entities.media import JobStatus
from velofetch.domain.repo.interfaces import MediaStorageRepository
from velofetch.utils.config import Settings, get_settings
from velofetch.utils.file_security import (
    cleanup_orphaned_tmp_files,
    verify_media_magic_bytes,
)
from velofetch.utils.logger import configure_logging, get_logger
from velofetch.utils.telemetry import DOWNLOAD_DURATION_SECONDS, EXTRACTION_COUNTER
from velofetch.utils.url_security import detect_platform

log = get_logger(__name__)


def _sanitize_filename(title: str, ext: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9 _-]", "", title).strip()[:80] or "velofetch_video"
    return f"{safe}.{ext}"


def build_zip_archive(zip_path: str, file_entries: list[tuple[str, str]]) -> str:
    """Bundle verified media files into a single ZIP archive."""
    with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_STORED) as zf:
        used_names: set[str] = set()
        for local_file, arc_name in file_entries:
            unique_name = arc_name
            counter = 2
            while unique_name in used_names:
                stem, ext = os.path.splitext(arc_name)
                unique_name = f"{stem}_{counter}{ext}"
                counter += 1
            used_names.add(unique_name)
            zf.write(local_file, arcname=unique_name)
    return zip_path


async def process_single_job(
    redis: Redis,
    raw_payload: str,
    settings: Settings,
    storage_repo: MediaStorageRepository | None = None,
    ytdlp_client: YtDlpClient | None = None,
) -> None:
    data = json.loads(raw_payload)
    job_id: str = data["job_id"]
    job_type: str = data.get("job_type", "single")
    source_url: str = data["source_url"]
    format_id: str = data["format_id"]
    platform = detect_platform(source_url).value
    storage = storage_repo or R2MediaStorageRepositoryImpl(settings)
    client = ytdlp_client or YtDlpClient(settings)

    os.makedirs(settings.tmp_download_dir, exist_ok=True)
    data["status"] = JobStatus.PROCESSING.value
    await redis.setex(f"velofetch:job:{job_id}", 1800, json.dumps(data))

    start_time = time.perf_counter()
    temp_files: list[str] = []

    try:
        if job_type == "batch_zip":
            urls: list[str] = data.get("source_urls", [source_url])
            zip_entries: list[tuple[str, str]] = []
            for idx, item_url in enumerate(urls, start=1):
                item_tpl = os.path.join(settings.tmp_download_dir, f"{job_id}_{idx}.%(ext)s")
                opts: dict[str, Any] = {
                    "format": format_id,
                    "outtmpl": item_tpl,
                    "merge_output_format": "mp4",
                    "noplaylist": True,
                    "max_filesize": settings.max_file_size_mb * 1024 * 1024,
                }
                dl_path, raw_title = await asyncio.to_thread(
                    client.download_with_retry, item_url, opts
                )
                temp_files.append(dl_path)
                verify_media_magic_bytes(dl_path)
                ext = os.path.splitext(dl_path)[1].lstrip(".") or "mp4"
                zip_entries.append((dl_path, _sanitize_filename(raw_title, ext)))

            zip_local_path = os.path.join(settings.tmp_download_dir, f"{job_id}.zip")
            temp_files.append(zip_local_path)
            await asyncio.to_thread(build_zip_archive, zip_local_path, zip_entries)
            friendly_name = f"VeloFetch_Batch_{len(zip_entries)}_Videos.zip"
            signed_url = await storage.store_and_sign(zip_local_path, friendly_name)
        else:
            output_template = os.path.join(settings.tmp_download_dir, f"{job_id}.%(ext)s")
            extra_opts: dict[str, Any] = {
                "format": format_id,
                "outtmpl": output_template,
                "merge_output_format": "mp4",
                "noplaylist": True,
                "max_filesize": settings.max_file_size_mb * 1024 * 1024,
            }
            downloaded_path, raw_title = await asyncio.to_thread(
                client.download_with_retry, source_url, extra_opts
            )
            temp_files.append(downloaded_path)
            verify_media_magic_bytes(downloaded_path)

            ext = os.path.splitext(downloaded_path)[1].lstrip(".") or "mp4"
            friendly_name = _sanitize_filename(raw_title, ext)
            signed_url = await storage.store_and_sign(downloaded_path, friendly_name)

        elapsed = time.perf_counter() - start_time
        DOWNLOAD_DURATION_SECONDS.labels(platform=platform).observe(elapsed)
        EXTRACTION_COUNTER.labels(platform=platform, outcome="success").inc()

        expires_at = datetime.now(UTC) + timedelta(seconds=settings.r2_presigned_ttl_seconds)
        data.update(
            {
                "status": JobStatus.READY.value,
                "filename": friendly_name,
                "download_url": signed_url,
                "expires_at": expires_at.isoformat(),
            }
        )
        await redis.setex(f"velofetch:job:{job_id}", 1800, json.dumps(data))
        log.info("download_job_ready", job_id=job_id, platform=platform, elapsed_s=round(elapsed, 2))
    except Exception as exc:  # noqa: BLE001
        EXTRACTION_COUNTER.labels(platform=platform, outcome="failed").inc()
        data.update({"status": JobStatus.FAILED.value, "error_message": str(exc)})
        await redis.setex(f"velofetch:job:{job_id}", 1800, json.dumps(data))
        await cast(Awaitable[int], redis.lpush("velofetch:dlq:downloads", json.dumps(data)))
        log.error("download_job_failed", job_id=job_id, platform=platform, error=str(exc))
    finally:
        # Clean up intermediate video files after ZIP creation or failure
        if job_type == "batch_zip":
            for path in temp_files:
                if not path.endswith(".zip") and os.path.exists(path):
                    os.remove(path)


async def run_worker_loop() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    storage_repo = R2MediaStorageRepositoryImpl(settings)
    ytdlp_client = YtDlpClient(settings)
    last_cleanup = 0.0

    log.info("velofetch_worker_started")
    try:
        while True:
            now = time.monotonic()
            if (now - last_cleanup) >= 600:
                cleanup_orphaned_tmp_files(
                    settings.tmp_download_dir, settings.tmp_cleanup_max_age_seconds
                )
                last_cleanup = now

            item = await cast(
                Awaitable[tuple[str, str] | None],
                redis.brpop(["velofetch:queue:downloads"], timeout=5),
            )
            if item:
                _, payload = item
                await process_single_job(redis, payload, settings, storage_repo, ytdlp_client)
    finally:
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(run_worker_loop())
