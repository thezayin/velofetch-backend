import asyncio
import json
import os
import re
import time
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import yt_dlp
from redis.asyncio import Redis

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


async def process_single_job(
    redis: Redis,
    raw_payload: str,
    settings: Settings,
    storage_repo: MediaStorageRepository | None = None,
) -> None:
    data = json.loads(raw_payload)
    job_id: str = data["job_id"]
    source_url: str = data["source_url"]
    format_id: str = data["format_id"]
    platform = detect_platform(source_url).value
    storage = storage_repo or R2MediaStorageRepositoryImpl(settings)

    os.makedirs(settings.tmp_download_dir, exist_ok=True)
    data["status"] = JobStatus.PROCESSING.value
    await redis.setex(f"velofetch:job:{job_id}", 1800, json.dumps(data))

    start_time = time.perf_counter()
    output_template = os.path.join(settings.tmp_download_dir, f"{job_id}.%(ext)s")
    ydl_opts: dict[str, Any] = {
        "format": format_id,
        "outtmpl": output_template,
        "merge_output_format": "mp4",
        "noplaylist": True,
        "max_filesize": settings.max_file_size_mb * 1024 * 1024,
        "quiet": True,
    }

    local_path: str | None = None
    try:
        local_path, raw_title = await asyncio.to_thread(_download_sync, source_url, ydl_opts)
        verify_media_magic_bytes(local_path)

        ext = os.path.splitext(local_path)[1].lstrip(".") or "mp4"
        friendly_name = _sanitize_filename(raw_title, ext)
        signed_url = await storage.store_and_sign(local_path, friendly_name)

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
        if local_path and os.path.exists(local_path):
            os.remove(local_path)
        EXTRACTION_COUNTER.labels(platform=platform, outcome="failed").inc()
        data.update({"status": JobStatus.FAILED.value, "error_message": str(exc)})
        await redis.setex(f"velofetch:job:{job_id}", 1800, json.dumps(data))
        await cast(Awaitable[int], redis.lpush("velofetch:dlq:downloads", json.dumps(data)))
        log.error("download_job_failed", job_id=job_id, platform=platform, error=str(exc))


def _download_sync(url: str, opts: dict[str, Any]) -> tuple[str, str]:
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        title = str(info.get("title") or "velofetch_video") if info else "velofetch_video"
        prepared = ydl.prepare_filename(info)
        merged = os.path.splitext(prepared)[0] + ".mp4"
        final_path = merged if os.path.exists(merged) else prepared
        return final_path, title


async def run_worker_loop() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    storage_repo = R2MediaStorageRepositoryImpl(settings)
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
                await process_single_job(redis, payload, settings, storage_repo)
    finally:
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(run_worker_loop())
