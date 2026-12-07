import json
import uuid
from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import cast

import nh3
from redis.asyncio import Redis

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
from velofetch.utils.url_security import extract_registered_domain, validate_public_url

JOB_TTL_SECONDS = 1800  # 30 minutes


class RedisDownloadQueueRepositoryImpl(DownloadQueueRepository):
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def enqueue_download(self, source_url: str, format_id: str) -> DownloadJob:
        safe_url = await validate_public_url(source_url)
        job_id = str(uuid.uuid4())
        job = DownloadJob(
            job_id=job_id,
            source_url=safe_url,
            format_id=format_id,
            status=JobStatus.QUEUED,
        )
        payload = {
            "job_id": job.job_id,
            "source_url": job.source_url,
            "format_id": job.format_id,
            "status": job.status.value,
            "created_at": datetime.now(UTC).isoformat(),
        }
        await self._redis.setex(f"velofetch:job:{job_id}", JOB_TTL_SECONDS, json.dumps(payload))
        await cast(Awaitable[int], self._redis.lpush("velofetch:queue:downloads", json.dumps(payload)))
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
        )


class RedisComplianceRepositoryImpl(ComplianceRepository):
    """Fast <1ms DMCA blocklist check backed by Redis Set (synced from Firestore)."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def is_blocked(self, url: str) -> bool:
        domain = extract_registered_domain(url)
        is_domain_blocked = await cast(
            Awaitable[int], self._redis.sismember("velofetch:dmca:domains", domain)
        )
        is_url_blocked = await cast(
            Awaitable[int], self._redis.sismember("velofetch:dmca:urls", url.strip())
        )
        return bool(is_domain_blocked or is_url_blocked)


class RedisContactRepositoryImpl(ContactRepository):
    """Stores sanitized GDPR contact submissions (mirrored to Firestore in production)."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def save_submission(self, submission: ContactSubmission) -> str:
        record_id = f"contact-{uuid.uuid4().hex[:12]}"
        clean_payload = {
            "id": record_id,
            "name": nh3.clean(submission.name, tags=set()),
            "email": submission.email,
            "message": nh3.clean(submission.message, tags=set()),
            "consent_timestamp": submission.consent_timestamp.isoformat(),
        }
        await cast(
            Awaitable[int],
            self._redis.hset("velofetch:gdpr:contacts", record_id, json.dumps(clean_payload)),
        )
        return record_id
