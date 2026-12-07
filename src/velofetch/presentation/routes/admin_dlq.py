import json
from collections.abc import Awaitable
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel
from redis.asyncio import Redis

from velofetch.domain.entities.media import JobStatus
from velofetch.presentation.middleware.security import require_admin_key
from velofetch.utils.logger import get_logger

log = get_logger(__name__)

DLQ_KEY = "velofetch:dlq:downloads"
QUEUE_KEY = "velofetch:queue:downloads"

router = APIRouter(
    prefix="/api/v1/admin/dlq",
    tags=["admin"],
    dependencies=[Depends(require_admin_key)],
)


class DlqJobSummary(BaseModel):
    job_id: str
    job_type: str = "single"
    source_url: str | None = None
    source_urls: list[str] | None = None
    format_id: str = "best"
    error_message: str | None = None
    replay_count: int = 0
    raw: dict[str, Any]


class DlqListResponse(BaseModel):
    total_count: int
    returned_count: int
    items: list[DlqJobSummary]


class DlqReplayResponse(BaseModel):
    job_id: str
    status: str
    replay_count: int
    message: str


class DlqBulkReplayResponse(BaseModel):
    replayed_count: int
    job_ids: list[str]
    message: str


class DlqPurgeResponse(BaseModel):
    purged_count: int
    message: str


def _get_redis(request: Request) -> Redis:
    redis: Redis | None = getattr(request.app.state, "redis", None)
    if redis is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Redis connection is unavailable.",
        )
    return redis


def _reset_payload_for_replay(payload: dict[str, Any]) -> tuple[str, int]:
    replay_count = int(payload.get("replay_count", 0)) + 1
    payload.update(
        {
            "status": JobStatus.QUEUED.value,
            "stage": "queued",
            "progress": 0,
            "error_message": None,
            "download_url": None,
            "downloaded_bytes": 0,
            "upload_bytes": 0,
            "replay_count": replay_count,
        }
    )
    return json.dumps(payload), replay_count


@router.get("", response_model=DlqListResponse)
async def list_dlq_jobs(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> DlqListResponse:
    """Inspect failed download jobs currently stored in the Redis dead-letter queue."""
    redis = _get_redis(request)
    total = int(await cast(Awaitable[int], redis.llen(DLQ_KEY)))
    raw_entries = await cast(Awaitable[list[str]], redis.lrange(DLQ_KEY, 0, limit - 1))

    items: list[DlqJobSummary] = []
    for raw_str in raw_entries:
        try:
            payload = json.loads(raw_str)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict) or "job_id" not in payload:
            continue
        items.append(
            DlqJobSummary(
                job_id=str(payload["job_id"]),
                job_type=str(payload.get("job_type", "single")),
                source_url=payload.get("source_url"),
                source_urls=payload.get("source_urls"),
                format_id=str(payload.get("format_id", "best")),
                error_message=payload.get("error_message"),
                replay_count=int(payload.get("replay_count", 0)),
                raw=payload,
            )
        )

    return DlqListResponse(
        total_count=total,
        returned_count=len(items),
        items=items,
    )


@router.post("/replay-all", response_model=DlqBulkReplayResponse)
async def replay_all_dlq_jobs(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> DlqBulkReplayResponse:
    """Pop up to `limit` failed jobs from the DLQ (oldest first) and re-enqueue them."""
    redis = _get_redis(request)
    replayed_ids: list[str] = []

    for _ in range(limit):
        raw_str = await cast(Awaitable[str | None], redis.rpop(DLQ_KEY))
        if raw_str is None:
            break
        try:
            parsed = json.loads(raw_str)
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict) or "job_id" not in parsed:
            continue

        job_id = str(parsed["job_id"])
        serialized, _ = _reset_payload_for_replay(parsed)

        await redis.setex(f"velofetch:job:{job_id}", 1800, serialized)
        await redis.publish(f"velofetch:events:{job_id}", serialized)
        await cast(Awaitable[int], redis.lpush(QUEUE_KEY, serialized))
        replayed_ids.append(job_id)

    log.info("dlq_bulk_replayed", replayed_count=len(replayed_ids))
    return DlqBulkReplayResponse(
        replayed_count=len(replayed_ids),
        job_ids=replayed_ids,
        message=f"Re-queued {len(replayed_ids)} job(s) from the dead-letter queue.",
    )


@router.delete("", response_model=DlqPurgeResponse)
async def purge_dlq_jobs(request: Request) -> DlqPurgeResponse:
    """Permanently delete all entries currently stored in the dead-letter queue."""
    redis = _get_redis(request)
    purged = int(await cast(Awaitable[int], redis.llen(DLQ_KEY)))
    if purged > 0:
        await redis.delete(DLQ_KEY)

    log.warning("dlq_purged", purged_count=purged)
    return DlqPurgeResponse(
        purged_count=purged,
        message=f"Purged {purged} job(s) from the dead-letter queue.",
    )


@router.post("/{job_id}/replay", response_model=DlqReplayResponse)
async def replay_dlq_job(job_id: str, request: Request) -> DlqReplayResponse:
    """Remove a failed job from the DLQ, reset its status to queued, and re-enqueue it."""
    redis = _get_redis(request)
    raw_entries = await cast(Awaitable[list[str]], redis.lrange(DLQ_KEY, 0, -1))

    matched_raw: str | None = None
    matched_payload: dict[str, Any] | None = None
    for raw_str in raw_entries:
        try:
            parsed = json.loads(raw_str)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and parsed.get("job_id") == job_id:
            matched_raw = raw_str
            matched_payload = parsed
            break

    if matched_raw is None or matched_payload is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job '{job_id}' was not found in the dead-letter queue.",
        )

    removed = int(await cast(Awaitable[int], redis.lrem(DLQ_KEY, 1, matched_raw)))
    if removed == 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job '{job_id}' was already removed or replayed by another request.",
        )

    serialized, replay_count = _reset_payload_for_replay(matched_payload)

    await redis.setex(f"velofetch:job:{job_id}", 1800, serialized)
    await redis.publish(f"velofetch:events:{job_id}", serialized)
    await cast(Awaitable[int], redis.lpush(QUEUE_KEY, serialized))

    log.info("dlq_job_replayed", job_id=job_id, replay_count=replay_count)
    return DlqReplayResponse(
        job_id=job_id,
        status=JobStatus.QUEUED.value,
        replay_count=replay_count,
        message="Job re-queued for worker processing.",
    )
