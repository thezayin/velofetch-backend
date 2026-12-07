import asyncio
import json
import uuid
from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import Any, cast

import nh3
from redis.asyncio import Redis

from velofetch.data.datasources.email_notifier import send_contact_alert_email
from velofetch.domain.entities.media import (
    ContactSubmission,
    DownloadJob,
    JobStatus,
)
from velofetch.domain.repo.interfaces import (
    ComplianceRepository,
    ContactRepository,
    DownloadQueueRepository,
)
from velofetch.domain.usecase.upload_policy import compute_media_cache_key
from velofetch.utils.config import Settings
from velofetch.utils.logger import get_logger
from velofetch.utils.url_security import extract_registered_domain, validate_public_url

log = get_logger(__name__)
JOB_TTL_SECONDS = 1800
DMCA_CACHE_TTL_SECONDS = 300
MIN_REMAINING_CACHE_TTL_SECONDS = 300


class RedisDownloadQueueRepositoryImpl(DownloadQueueRepository):
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def enqueue_download(self, source_url: str, format_id: str) -> DownloadJob:
        safe_url = await validate_public_url(source_url)
        cache_key = compute_media_cache_key(safe_url, format_id)

        # 1. Fast deduplication hit: reuse existing R2 presigned URL if still fresh
        cached_raw = await self._redis.get(cache_key)
        cached_ttl = await cast(Awaitable[int], self._redis.ttl(cache_key))
        if cached_raw and cached_ttl > MIN_REMAINING_CACHE_TTL_SECONDS:
            cached = json.loads(cached_raw)
            job_id = str(uuid.uuid4())
            expires_raw = cached.get("expires_at")
            payload = {
                "job_id": job_id,
                "job_type": "single",
                "source_url": safe_url,
                "format_id": format_id,
                "status": JobStatus.READY.value,
                "stage": "ready",
                "progress": 100,
                "filename": cached.get("filename"),
                "download_url": cached.get("download_url"),
                "expires_at": expires_raw,
                "created_at": datetime.now(UTC).isoformat(),
            }
            await self._redis.setex(
                f"velofetch:job:{job_id}", JOB_TTL_SECONDS, json.dumps(payload)
            )
            log.info("download_cache_hit", job_id=job_id, cache_key=cache_key)
            return DownloadJob(
                job_id=job_id,
                source_url=safe_url,
                format_id=format_id,
                status=JobStatus.READY,
                download_url=cached.get("download_url"),
                filename=cached.get("filename"),
                expires_at=datetime.fromisoformat(expires_raw) if expires_raw else None,
                stage="ready",
                progress=100,
            )

        # 2. Singleflight coalescing: attach to an active in-flight job if one exists
        inflight_key = f"{cache_key}:inflight"
        existing_job_id = await self._redis.get(inflight_key)
        if existing_job_id:
            existing_job = await self.get_job_status(existing_job_id)
            if existing_job and existing_job.status in (
                JobStatus.QUEUED,
                JobStatus.PROCESSING,
                JobStatus.READY,
            ):
                log.info("download_singleflight_coalesced", job_id=existing_job.job_id)
                return existing_job

        job_id = str(uuid.uuid4())
        job = DownloadJob(
            job_id=job_id,
            source_url=safe_url,
            format_id=format_id,
            status=JobStatus.QUEUED,
            stage="queued",
            progress=0,
        )
        payload = {
            "job_id": job.job_id,
            "job_type": "single",
            "source_url": job.source_url,
            "format_id": job.format_id,
            "cache_key": cache_key,
            "status": job.status.value,
            "stage": "queued",
            "progress": 0,
            "created_at": datetime.now(UTC).isoformat(),
        }
        await self._redis.setex(
            f"velofetch:job:{job_id}", JOB_TTL_SECONDS, json.dumps(payload)
        )
        await self._redis.setex(inflight_key, 300, job_id)
        await cast(
            Awaitable[int],
            self._redis.lpush("velofetch:queue:downloads", json.dumps(payload)),
        )
        return job

    async def enqueue_batch_download(
        self, source_urls: list[str], format_id: str
    ) -> DownloadJob:
        safe_urls = [await validate_public_url(u) for u in source_urls]
        job_id = str(uuid.uuid4())
        job = DownloadJob(
            job_id=job_id,
            source_url=safe_urls[0],
            format_id=format_id,
            status=JobStatus.QUEUED,
            stage="queued",
            progress=0,
        )
        payload = {
            "job_id": job.job_id,
            "job_type": "batch_zip",
            "source_url": safe_urls[0],
            "source_urls": safe_urls,
            "format_id": job.format_id,
            "status": job.status.value,
            "stage": "queued",
            "progress": 0,
            "created_at": datetime.now(UTC).isoformat(),
        }
        await self._redis.setex(
            f"velofetch:job:{job_id}", JOB_TTL_SECONDS, json.dumps(payload)
        )
        await cast(
            Awaitable[int],
            self._redis.lpush("velofetch:queue:downloads", json.dumps(payload)),
        )
        return job

    async def get_job_status(self, job_id: str) -> DownloadJob | None:
        raw = await self._redis.get(f"velofetch:job:{job_id}")
        if not raw:
            return None
        data = json.loads(raw)
        expires_raw = data.get("expires_at")
        return DownloadJob(
            job_id=data["job_id"],
            source_url=data["source_url"],
            format_id=data["format_id"],
            status=JobStatus(data["status"]),
            download_url=data.get("download_url"),
            filename=data.get("filename"),
            error_message=data.get("error_message"),
            expires_at=datetime.fromisoformat(expires_raw) if expires_raw else None,
            stage=data.get("stage"),
            progress=data.get("progress"),
        )


class HybridComplianceRepositoryImpl(ComplianceRepository):
    """Checks Redis first (<1ms); on cache miss, queries Firestore dmca_blocklist and caches."""

    def __init__(self, redis: Redis, firestore_db: Any | None = None) -> None:
        self._redis = redis
        self._db = firestore_db

    async def is_blocked(self, url: str) -> bool:
        clean_url = url.strip()
        domain = extract_registered_domain(clean_url)

        is_domain_blocked = await cast(
            Awaitable[int], self._redis.sismember("velofetch:dmca:domains", domain)
        )
        is_url_blocked = await cast(
            Awaitable[int], self._redis.sismember("velofetch:dmca:urls", clean_url)
        )
        if is_domain_blocked or is_url_blocked:
            return True

        if self._db is None:
            return False

        blocked_in_firestore = await asyncio.to_thread(
            self._check_firestore_sync, domain, clean_url
        )
        if blocked_in_firestore:
            await cast(
                Awaitable[int], self._redis.sadd("velofetch:dmca:domains", domain)
            )
            await cast(
                Awaitable[bool],
                self._redis.expire("velofetch:dmca:domains", DMCA_CACHE_TTL_SECONDS),
            )
        return blocked_in_firestore

    def _check_firestore_sync(self, domain: str, clean_url: str) -> bool:
        db = self._db
        if db is None:
            return False
        try:
            doc = db.collection("dmca_blocklist").document(domain).get()
            if doc.exists:
                return True
            query = (
                db.collection("dmca_blocklist")
                .where("blocked_url", "==", clean_url)
                .limit(1)
                .get()
            )
            return len(list(query)) > 0
        except Exception as exc:  # noqa: BLE001
            log.warning("firestore_dmca_lookup_failed", domain=domain, error=str(exc))
            return False


class HybridContactRepositoryImpl(ContactRepository):
    """Persists sanitized GDPR contact messages to Firestore + Redis and sends email alert."""

    def __init__(
        self,
        redis: Redis,
        settings: Settings,
        firestore_db: Any | None = None,
    ) -> None:
        self._redis = redis
        self._settings = settings
        self._db = firestore_db

    async def save_submission(self, submission: ContactSubmission) -> str:
        record_id = f"contact-{uuid.uuid4().hex[:12]}"
        clean_name = nh3.clean(submission.name, tags=set())
        clean_message = nh3.clean(submission.message, tags=set())

        clean_payload = {
            "id": record_id,
            "name": clean_name,
            "email": submission.email,
            "message": clean_message,
            "consent_timestamp": submission.consent_timestamp.isoformat(),
        }

        await cast(
            Awaitable[int],
            self._redis.hset(
                "velofetch:gdpr:contacts", record_id, json.dumps(clean_payload)
            ),
        )

        if self._db is not None:
            await asyncio.to_thread(
                self._write_firestore_sync, record_id, clean_payload
            )

        await send_contact_alert_email(
            self._settings,
            reference_id=record_id,
            sender_name=clean_name,
            sender_email=submission.email,
            message=clean_message,
        )
        return record_id

    def _write_firestore_sync(self, record_id: str, payload: dict[str, Any]) -> None:
        db = self._db
        if db is None:
            return
        try:
            db.collection("gdpr_contacts").document(record_id).set(payload)
        except Exception as exc:  # noqa: BLE001
            log.error(
                "firestore_contact_write_failed", record_id=record_id, error=str(exc)
            )
