import asyncio
import json
import os
import time
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import yt_dlp
from redis.asyncio import Redis

from velofetch.domain.entities.media import JobStatus
from velofetch.utils.config import Settings, get_settings
from velofetch.utils.logger import configure_logging, get_logger
from velofetch.utils.telemetry import DOWNLOAD_DURATION_SECONDS, EXTRACTION_COUNTER
from velofetch.utils.url_security import detect_platform

log = get_logger(__name__)


async def process_single_job(redis: Redis, raw_payload: str, settings: Settings) -> None:
    data = json.loads(raw_payload)
    job_id: str = data["job_id"]
    source_url: str = data["source_url"]
    format_id: str = data["format_id"]
    platform = detect_platform(source_url).value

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

    try:
        final_path = await asyncio.to_thread(_download_sync, source_url, ydl_opts, job_id, settings)
        elapsed = time.perf_counter() - start_time
        DOWNLOAD_DURATION_SECONDS.labels(platform=platform).observe(elapsed)
        EXTRACTION_COUNTER.labels(platform=platform, outcome="success").inc()

        expires_at = datetime.now(UTC) + timedelta(minutes=30)
        data.update(
            {
                "status": JobStatus.READY.value,
                "filename": os.path.basename(final_path),
                "download_url": f"/downloads/{os.path.basename(final_path)}",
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


def _download_sync(url: str, opts: dict[str, Any], job_id: str, settings: Settings) -> str:
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        prepared = ydl.prepare_filename(info)
        merged = os.path.splitext(prepared)[0] + ".mp4"
        return merged if os.path.exists(merged) else prepared


async def run_worker_loop() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    log.info("velofetch_worker_started")
    try:
        while True:
            item = await cast(
                Awaitable[tuple[str, str] | None],
                redis.brpop(["velofetch:queue:downloads"], timeout=5),
            )
            if item:
                _, payload = item
                await process_single_job(redis, payload, settings)
    finally:
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(run_worker_loop())
