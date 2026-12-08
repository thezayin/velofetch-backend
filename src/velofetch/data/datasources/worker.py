import asyncio
import json
import os
import re
import time
import zipfile
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from prometheus_client import start_http_server
from redis.asyncio import Redis

from velofetch.data.datasources.ytdlp_options import YtDlpClient
from velofetch.data.repo.storage_repo import R2MediaStorageRepositoryImpl
from velofetch.domain.entities.media import JobStatus
from velofetch.domain.repo.interfaces import MediaStorageRepository
from velofetch.domain.usecase.upload_policy import compute_media_cache_key
from velofetch.utils.config import Settings, get_settings
from velofetch.utils.file_security import (
    cleanup_orphaned_tmp_files,
    verify_media_magic_bytes,
)
from velofetch.utils.logger import configure_logging, get_logger
from velofetch.utils.telemetry import (
    ACTIVE_WORKER_JOBS,
    DOWNLOAD_DURATION_SECONDS,
    EXTRACTION_COUNTER,
)
from velofetch.utils.url_security import detect_platform

log = get_logger(__name__)


_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


def _strip_ansi(text: str) -> str:
    """Remove ANSI terminal color/style escape sequences from error messages."""
    return _ANSI_ESCAPE_RE.sub("", text).strip()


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


def _format_user_error(raw_message: str, platform: str = "") -> str:
    cleaned = _strip_ansi(raw_message)
    lowered = cleaned.lower()
    if (
        "requested format is not available" in lowered
        or "failed to extract any player response" in lowered
        or "sign in to confirm" in lowered
    ):
        if platform == "youtube":
            return (
                "Direct download is currently unavailable for this YouTube video "
                "on our cloud server."
            )
        return "The requested video quality or format is unavailable for this link."
    if "private video" in lowered or "video unavailable" in lowered:
        return "This video is private, removed, or unavailable."
    return cleaned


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
    cache_key: str = data.get("cache_key") or compute_media_cache_key(
        source_url, format_id
    )
    inflight_key = f"{cache_key}:inflight"
    platform = detect_platform(source_url).value
    storage = storage_repo or R2MediaStorageRepositoryImpl(settings)
    client = ytdlp_client or YtDlpClient(settings)
    loop = asyncio.get_running_loop()

    os.makedirs(settings.tmp_download_dir, exist_ok=True)
    last_published_pct = -1
    last_emit_ts = 0.0

    channel = f"velofetch:events:job:{job_id}"

    async def _publish_progress(
        stage: str,
        pct: int,
        downloaded_bytes: int | None = None,
        total_bytes: int | None = None,
        upload_bytes: int | None = None,
    ) -> None:
        nonlocal last_published_pct
        clamped = max(0, min(99, pct))
        if (
            clamped <= last_published_pct
            and data.get("stage") == stage
            and upload_bytes is None
            and downloaded_bytes is None
        ):
            return
        last_published_pct = max(last_published_pct, clamped)
        data["status"] = JobStatus.PROCESSING.value
        data["stage"] = stage
        data["progress"] = clamped
        if downloaded_bytes is not None:
            data["downloaded_bytes"] = downloaded_bytes
        if total_bytes is not None:
            data["total_bytes"] = total_bytes
        if upload_bytes is not None:
            data["upload_bytes"] = upload_bytes
        serialized = json.dumps(data)
        await redis.setex(f"velofetch:job:{job_id}", 1800, serialized)
        await redis.publish(channel, serialized)

    def _schedule_progress(
        stage: str,
        pct: int,
        force: bool = False,
        downloaded_bytes: int | None = None,
        total_bytes: int | None = None,
        upload_bytes: int | None = None,
    ) -> None:
        nonlocal last_emit_ts
        now = time.monotonic()
        if not force and (now - last_emit_ts) < 0.25:
            return
        last_emit_ts = now
        asyncio.run_coroutine_threadsafe(
            _publish_progress(stage, pct, downloaded_bytes, total_bytes, upload_bytes),
            loop,
        )

    def _ytdlp_hook(d: dict[str, Any]) -> None:
        status_val = d.get("status")
        if status_val == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes") or 0
            frag_idx = d.get("fragment_index") or 0
            frag_cnt = d.get("fragment_count") or 0
            dl_int = int(downloaded) if downloaded else None
            tot_int = int(total) if total > 0 else None
            if total > 0:
                pct = 5 + int((downloaded / total) * 60)  # 5% -> 65%
                _schedule_progress(
                    "downloading", pct, downloaded_bytes=dl_int, total_bytes=tot_int
                )
            elif frag_cnt > 0 and frag_idx > 0:
                pct = 5 + int((frag_idx / frag_cnt) * 60)  # 5% -> 65%
                _schedule_progress(
                    "downloading", pct, downloaded_bytes=dl_int, total_bytes=tot_int
                )
            elif downloaded > 0:
                # Smooth asymptotic ramp (5% -> 60%) when YouTube omits Content-Length
                mb = downloaded / (1024 * 1024)
                pct = 5 + int(55 * (mb / (mb + 10.0)))
                _schedule_progress(
                    "downloading", pct, downloaded_bytes=dl_int, total_bytes=tot_int
                )
        elif status_val == "finished":
            final_bytes = (
                int(d.get("total_bytes") or d.get("downloaded_bytes") or 0) or None
            )
            _schedule_progress(
                "merging",
                68,
                force=True,
                downloaded_bytes=final_bytes,
                total_bytes=final_bytes,
            )

    def _upload_hook(transferred: int, total: int) -> None:
        if total > 0:
            pct = 70 + int((transferred / total) * 29)
            is_complete = transferred >= total
            _schedule_progress(
                "uploading",
                pct,
                force=is_complete,
                upload_bytes=int(transferred),
                total_bytes=int(total),
            )

    await _publish_progress("downloading", 5)

    start_time = time.perf_counter()
    temp_files: list[str] = []

    try:
        if job_type == "batch_zip":
            urls: list[str] = data.get("source_urls", [source_url])
            zip_entries: list[tuple[str, str]] = []
            for idx, item_url in enumerate(urls, start=1):
                item_tpl = os.path.join(
                    settings.tmp_download_dir, f"{job_id}_{idx}.%(ext)s"
                )
                opts: dict[str, Any] = {
                    "format": format_id,
                    "outtmpl": item_tpl,
                    "merge_output_format": "mp4",
                    "noplaylist": True,
                    "max_filesize": settings.max_file_size_mb * 1024 * 1024,
                    "progress_hooks": [_ytdlp_hook],
                }
                dl_path, raw_title = await asyncio.to_thread(
                    client.download_with_retry, item_url, opts
                )
                temp_files.append(dl_path)
                verify_media_magic_bytes(dl_path)
                ext = os.path.splitext(dl_path)[1].lstrip(".") or "mp4"
                zip_entries.append((dl_path, _sanitize_filename(raw_title, ext)))

            await _publish_progress("merging", 68)
            zip_local_path = os.path.join(settings.tmp_download_dir, f"{job_id}.zip")
            temp_files.append(zip_local_path)
            await asyncio.to_thread(build_zip_archive, zip_local_path, zip_entries)
            friendly_name = f"VeloFetch_Batch_{len(zip_entries)}_Videos.zip"
            await _publish_progress("uploading", 70)
            signed_url = await storage.store_and_sign(
                zip_local_path, friendly_name, progress_callback=_upload_hook
            )
        else:
            output_template = os.path.join(
                settings.tmp_download_dir, f"{job_id}.%(ext)s"
            )
            extra_opts: dict[str, Any] = {
                "format": format_id,
                "outtmpl": output_template,
                "merge_output_format": "mp4",
                "noplaylist": True,
                "max_filesize": settings.max_file_size_mb * 1024 * 1024,
                "progress_hooks": [_ytdlp_hook],
            }
            downloaded_path, raw_title = await asyncio.to_thread(
                client.download_with_retry, source_url, extra_opts
            )
            temp_files.append(downloaded_path)
            verify_media_magic_bytes(downloaded_path)

            ext = os.path.splitext(downloaded_path)[1].lstrip(".") or "mp4"
            friendly_name = _sanitize_filename(raw_title, ext)
            await _publish_progress("uploading", 70)
            signed_url = await storage.store_and_sign(
                downloaded_path, friendly_name, progress_callback=_upload_hook
            )

        elapsed = time.perf_counter() - start_time
        DOWNLOAD_DURATION_SECONDS.labels(platform=platform).observe(elapsed)
        EXTRACTION_COUNTER.labels(platform=platform, outcome="success").inc()

        final_file_size = (
            os.path.getsize(temp_files[-1])
            if temp_files and os.path.exists(temp_files[-1])
            else None
        )
        resolved_total = data.get("total_bytes") or final_file_size
        resolved_dl = data.get("downloaded_bytes") or resolved_total
        resolved_ul = resolved_total
        expires_at = datetime.now(UTC) + timedelta(
            seconds=settings.r2_presigned_ttl_seconds
        )
        data.update(
            {
                "status": JobStatus.READY.value,
                "stage": "ready",
                "progress": 100,
                "filename": friendly_name,
                "download_url": signed_url,
                "expires_at": expires_at.isoformat(),
                "downloaded_bytes": resolved_dl,
                "total_bytes": resolved_total,
                "upload_bytes": resolved_ul,
            }
        )
        ready_serialized = json.dumps(data)
        await redis.setex(f"velofetch:job:{job_id}", 1800, ready_serialized)
        await redis.publish(channel, ready_serialized)

        if job_type == "single":
            cache_payload = {
                "filename": friendly_name,
                "download_url": signed_url,
                "expires_at": expires_at.isoformat(),
            }
            await redis.setex(
                cache_key,
                settings.r2_presigned_ttl_seconds,
                json.dumps(cache_payload),
            )
            await redis.delete(inflight_key)

        log.info(
            "download_job_ready",
            job_id=job_id,
            platform=platform,
            elapsed_s=round(elapsed, 2),
        )
    except Exception as exc:  # noqa: BLE001
        EXTRACTION_COUNTER.labels(platform=platform, outcome="failed").inc()
        data.update(
            {
                "status": JobStatus.FAILED.value,
                "stage": "failed",
                "error_message": _format_user_error(str(exc), platform),
            }
        )
        failed_serialized = json.dumps(data)
        await redis.setex(f"velofetch:job:{job_id}", 1800, failed_serialized)
        await redis.publish(channel, failed_serialized)
        await redis.delete(inflight_key)
        await cast(
            Awaitable[int], redis.lpush("velofetch:dlq:downloads", json.dumps(data))
        )
        log.error(
            "download_job_failed", job_id=job_id, platform=platform, error=str(exc)
        )
    finally:
        for path in temp_files:
            if os.path.exists(path):
                os.remove(path)
        if os.path.isdir(settings.tmp_download_dir):
            for entry in os.scandir(settings.tmp_download_dir):
                if entry.is_file() and entry.name.startswith(job_id):
                    try:
                        os.remove(entry.path)
                    except OSError:
                        pass


async def run_worker_loop(
    max_iterations: int | None = None,
    redis_client: Redis | None = None,
) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    redis = redis_client or Redis.from_url(settings.redis_url, decode_responses=True)
    owns_redis = redis_client is None
    storage_repo = R2MediaStorageRepositoryImpl(settings)
    ytdlp_client = YtDlpClient(settings)
    max_concurrency = max(1, settings.worker_max_concurrent_jobs)
    semaphore = asyncio.Semaphore(max_concurrency)
    active_tasks: set[asyncio.Task[None]] = set()
    last_cleanup = 0.0
    iterations = 0

    async def _run_bounded(raw_payload: str) -> None:
        ACTIVE_WORKER_JOBS.inc()
        try:
            await process_single_job(
                redis, raw_payload, settings, storage_repo, ytdlp_client
            )
        except Exception as exc:  # noqa: BLE001
            log.error("worker_task_unhandled_error", error=str(exc))
        finally:
            ACTIVE_WORKER_JOBS.dec()
            semaphore.release()

    if owns_redis and settings.worker_metrics_port > 0:
        start_http_server(settings.worker_metrics_port, addr="0.0.0.0")
        log.info("velofetch_worker_metrics_started", port=settings.worker_metrics_port)

    log.info("velofetch_worker_started", max_concurrency=max_concurrency)
    try:
        while max_iterations is None or iterations < max_iterations:
            iterations += 1
            now = time.monotonic()
            if (now - last_cleanup) >= 600:
                cleanup_orphaned_tmp_files(
                    settings.tmp_download_dir, settings.tmp_cleanup_max_age_seconds
                )
                last_cleanup = now

            # Acquire a concurrency slot BEFORE popping from Redis so excess jobs stay safely queued
            await semaphore.acquire()
            try:
                item = await cast(
                    Awaitable[tuple[str, str] | None],
                    redis.brpop(["velofetch:queue:downloads"], timeout=5),
                )
            except BaseException:
                semaphore.release()
                raise

            if not item:
                semaphore.release()
                continue

            _, payload = item
            task = asyncio.create_task(_run_bounded(payload))
            active_tasks.add(task)
            task.add_done_callback(active_tasks.discard)
    finally:
        if active_tasks:
            log.info("velofetch_worker_draining_tasks", in_flight=len(active_tasks))
            await asyncio.gather(*active_tasks, return_exceptions=True)
        if owns_redis:
            await redis.aclose()


if __name__ == "__main__":
    asyncio.run(run_worker_loop())
