import asyncio
import json
import os
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse, StreamingResponse

from velofetch.data.repo.extractor_repo import YtDlpExtractorRepositoryImpl
from velofetch.data.repo.queue_and_compliance_repo import (
    HybridComplianceRepositoryImpl,
    HybridContactRepositoryImpl,
    RedisDownloadQueueRepositoryImpl,
)
from velofetch.domain.entities.errors import (
    BlockedDomainError,
    DomainError,
    ExtractionError,
    JobNotFoundError,
    UnsafeUrlError,
)
from velofetch.domain.usecase.inspect_url import (
    InspectUrlUseCase,
    InspectUrlUseCaseImpl,
)
from velofetch.domain.usecase.prepare_download import (
    PrepareDownloadUseCase,
    PrepareDownloadUseCaseImpl,
)
from velofetch.domain.usecase.submit_contact import (
    SubmitContactUseCase,
    SubmitContactUseCaseImpl,
)
from velofetch.presentation.middleware.security import rate_limiter, verify_turnstile
from velofetch.presentation.schemas.api_schemas import (
    BatchDownloadRequest,
    ContactRequest,
    ContactResponse,
    DownloadJobResponse,
    DownloadRequest,
    InspectRequest,
    InspectResponse,
    MediaFormatResponse,
    MediaItemResponse,
    PublicConfigResponse,
)
from velofetch.utils.config import Settings, get_settings

router = APIRouter(prefix="/api/v1", tags=["v1"])

SettingsDep = Annotated[Settings, Depends(get_settings)]


def get_inspect_usecase(request: Request, settings: SettingsDep) -> InspectUrlUseCase:
    redis = request.app.state.redis
    firestore_db = getattr(request.app.state, "firestore", None)
    return InspectUrlUseCaseImpl(
        compliance_repo=HybridComplianceRepositoryImpl(redis, firestore_db),
        extractor_repo=YtDlpExtractorRepositoryImpl(settings),
    )


def get_download_usecase(request: Request) -> PrepareDownloadUseCase:
    redis = request.app.state.redis
    firestore_db = getattr(request.app.state, "firestore", None)
    return PrepareDownloadUseCaseImpl(
        compliance_repo=HybridComplianceRepositoryImpl(redis, firestore_db),
        queue_repo=RedisDownloadQueueRepositoryImpl(redis),
    )


def get_contact_usecase(
    request: Request, settings: SettingsDep
) -> SubmitContactUseCase:
    redis = request.app.state.redis
    firestore_db = getattr(request.app.state, "firestore", None)
    return SubmitContactUseCaseImpl(
        contact_repo=HybridContactRepositoryImpl(redis, settings, firestore_db)
    )


InspectUseCaseDep = Annotated[InspectUrlUseCase, Depends(get_inspect_usecase)]
DownloadUseCaseDep = Annotated[PrepareDownloadUseCase, Depends(get_download_usecase)]
ContactUseCaseDep = Annotated[SubmitContactUseCase, Depends(get_contact_usecase)]


def _raise_http_for_domain_error(exc: DomainError) -> None:
    if isinstance(exc, UnsafeUrlError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    if isinstance(exc, BlockedDomainError):
        raise HTTPException(
            status_code=status.HTTP_451_UNAVAILABLE_FOR_LEGAL_REASONS, detail=str(exc)
        ) from exc
    if isinstance(exc, JobNotFoundError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    if isinstance(exc, ExtractionError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
    ) from exc


@router.post(
    "/inspect",
    response_model=InspectResponse,
    dependencies=[Depends(rate_limiter(setting_attr="rate_limit_inspect_per_minute"))],
)
async def inspect_url(
    body: InspectRequest,
    settings: SettingsDep,
    usecase: InspectUseCaseDep,
) -> InspectResponse:
    await verify_turnstile(body.turnstile_token, settings)
    try:
        result = await usecase.execute(body.url)
    except DomainError as exc:
        _raise_http_for_domain_error(exc)

    items = [
        MediaItemResponse(
            id=item.id,
            title=item.title,
            source_url=item.source_url,
            platform=item.platform,
            thumbnail_url=item.thumbnail_url,
            author=item.author,
            duration_seconds=item.duration_seconds,
            formats=[
                MediaFormatResponse(
                    format_id=f.format_id,
                    quality_label=f.quality_label,
                    ext=f.ext,
                    has_video=f.has_video,
                    has_audio=f.has_audio,
                    is_watermark_free=f.is_watermark_free,
                    filesize_bytes=f.filesize_bytes,
                )
                for f in item.formats
            ],
        )
        for item in result.items
    ]
    return InspectResponse(
        source_url=result.source_url,
        platform=result.platform,
        is_multi_video=result.is_multi_video,
        count=len(items),
        items=items,
    )


@router.post(
    "/download",
    response_model=DownloadJobResponse,
    dependencies=[Depends(rate_limiter(setting_attr="rate_limit_download_per_minute"))],
)
async def enqueue_download(
    body: DownloadRequest,
    usecase: DownloadUseCaseDep,
) -> DownloadJobResponse:
    try:
        job = await usecase.enqueue(body.source_url, body.format_id)
    except DomainError as exc:
        _raise_http_for_domain_error(exc)

    return DownloadJobResponse(
        job_id=job.job_id,
        status=job.status,
        download_url=job.download_url,
        filename=job.filename,
        error_message=job.error_message,
        expires_at=job.expires_at,
        stage=job.stage,
        progress=job.progress,
    )


@router.post(
    "/download/batch",
    response_model=DownloadJobResponse,
    dependencies=[Depends(rate_limiter(setting_attr="rate_limit_batch_per_minute"))],
)
async def enqueue_batch_download(
    body: BatchDownloadRequest,
    usecase: DownloadUseCaseDep,
) -> DownloadJobResponse:
    try:
        job = await usecase.enqueue_batch(body.source_urls, body.format_id)
    except DomainError as exc:
        _raise_http_for_domain_error(exc)

    return DownloadJobResponse(
        job_id=job.job_id,
        status=job.status,
        download_url=job.download_url,
        filename=job.filename,
        error_message=job.error_message,
        expires_at=job.expires_at,
        stage=job.stage,
        progress=job.progress,
    )


@router.get("/jobs/{job_id}/events")
async def stream_job_events(
    job_id: str,
    request: Request,
    usecase: DownloadUseCaseDep,
) -> StreamingResponse:
    """Stream real-time job progress via Server-Sent Events backed by Redis Pub/Sub."""
    initial_job = await usecase.get_status(job_id)
    redis = getattr(request.app.state, "redis", None)

    def _format_sse(payload: dict[str, object]) -> str:
        return f"event: progress\ndata: {json.dumps(payload)}\n\n"

    async def _event_generator() -> AsyncIterator[str]:
        initial_payload: dict[str, object] = {
            "job_id": initial_job.job_id,
            "status": initial_job.status.value,
            "download_url": initial_job.download_url,
            "filename": initial_job.filename,
            "error_message": initial_job.error_message,
            "expires_at": initial_job.expires_at.isoformat()
            if initial_job.expires_at
            else None,
            "stage": initial_job.stage,
            "progress": initial_job.progress,
            "downloaded_bytes": initial_job.downloaded_bytes,
            "total_bytes": initial_job.total_bytes,
            "upload_bytes": initial_job.upload_bytes,
        }
        yield _format_sse(initial_payload)

        if initial_job.status.value in ("ready", "failed") or redis is None:
            return

        pubsub = redis.pubsub()
        channel = f"velofetch:events:job:{job_id}"
        await pubsub.subscribe(channel)
        try:
            # Re-check state after subscribing to eliminate any subscribe-race window
            latest_job = await usecase.get_status(job_id)
            if (
                latest_job.progress != initial_job.progress
                or latest_job.status != initial_job.status
            ):
                latest_payload: dict[str, object] = {
                    "job_id": latest_job.job_id,
                    "status": latest_job.status.value,
                    "download_url": latest_job.download_url,
                    "filename": latest_job.filename,
                    "error_message": latest_job.error_message,
                    "expires_at": latest_job.expires_at.isoformat()
                    if latest_job.expires_at
                    else None,
                    "stage": latest_job.stage,
                    "progress": latest_job.progress,
                    "downloaded_bytes": latest_job.downloaded_bytes,
                    "total_bytes": latest_job.total_bytes,
                    "upload_bytes": latest_job.upload_bytes,
                }
                yield _format_sse(latest_payload)
                if latest_job.status.value in ("ready", "failed"):
                    return

            while True:
                if await request.is_disconnected():
                    break
                msg = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=5.0
                )
                if msg is None:
                    polled_job = await usecase.get_status(job_id)
                    polled_payload: dict[str, object] = {
                        "job_id": polled_job.job_id,
                        "status": polled_job.status.value,
                        "download_url": polled_job.download_url,
                        "filename": polled_job.filename,
                        "error_message": polled_job.error_message,
                        "expires_at": polled_job.expires_at.isoformat()
                        if polled_job.expires_at
                        else None,
                        "stage": polled_job.stage,
                        "progress": polled_job.progress,
                        "downloaded_bytes": getattr(
                            polled_job, "downloaded_bytes", None
                        ),
                        "total_bytes": getattr(polled_job, "total_bytes", None),
                        "upload_bytes": getattr(polled_job, "upload_bytes", None),
                    }
                    if polled_job.status.value in ("ready", "failed"):
                        yield _format_sse(polled_payload)
                        break
                    yield _format_sse(polled_payload)
                    await asyncio.sleep(0.05)
                    continue
                raw_data = msg.get("data")
                if isinstance(raw_data, bytes):
                    raw_data = raw_data.decode("utf-8")
                if isinstance(raw_data, str):
                    parsed = json.loads(raw_data)
                    event_payload: dict[str, object] = {
                        "job_id": parsed.get("job_id", job_id),
                        "status": parsed.get("status"),
                        "download_url": parsed.get("download_url"),
                        "filename": parsed.get("filename"),
                        "error_message": parsed.get("error_message"),
                        "expires_at": parsed.get("expires_at"),
                        "stage": parsed.get("stage"),
                        "progress": parsed.get("progress"),
                        "downloaded_bytes": parsed.get("downloaded_bytes"),
                        "total_bytes": parsed.get("total_bytes"),
                        "upload_bytes": parsed.get("upload_bytes"),
                    }
                    yield _format_sse(event_payload)
                    if event_payload["status"] in ("ready", "failed"):
                        break
        finally:
            await pubsub.unsubscribe(channel)
            await pubsub.aclose()

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/status/{job_id}", response_model=DownloadJobResponse)
async def get_download_status(
    job_id: str,
    usecase: DownloadUseCaseDep,
) -> DownloadJobResponse:
    try:
        job = await usecase.get_status(job_id)
    except DomainError as exc:
        _raise_http_for_domain_error(exc)

    return DownloadJobResponse(
        job_id=job.job_id,
        status=job.status,
        download_url=job.download_url,
        filename=job.filename,
        error_message=job.error_message,
        expires_at=job.expires_at,
        stage=job.stage,
        progress=job.progress,
    )


@router.post(
    "/contact",
    response_model=ContactResponse,
    dependencies=[Depends(rate_limiter(limit_per_minute=5))],
)
async def submit_contact(
    body: ContactRequest,
    settings: SettingsDep,
    usecase: ContactUseCaseDep,
) -> ContactResponse:
    if not body.gdpr_consent:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="GDPR consent is required before submitting.",
        )
    await verify_turnstile(body.turnstile_token, settings)
    ref_id = await usecase.execute(body.name, str(body.email), body.message)
    return ContactResponse(reference_id=ref_id)


@router.get("/config", response_model=PublicConfigResponse)
async def get_public_config(settings: SettingsDep) -> PublicConfigResponse:
    return PublicConfigResponse(
        ads_enabled=True,
        countdown_seconds=5,
        max_file_size_mb=settings.max_file_size_mb,
        supported_platforms=[
            "tiktok",
            "instagram",
            "youtube",
            "facebook",
            "twitter",
            "generic",
        ],
    )


@router.get("/files/{filename}", include_in_schema=False)
async def serve_local_dev_file(filename: str, settings: SettingsDep) -> FileResponse:
    """Serves temporary local files in development mode when R2 is not configured."""
    safe_name = os.path.basename(filename)
    full_path = os.path.join(settings.tmp_download_dir, safe_name)
    if not os.path.isfile(full_path):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="File expired or missing."
        )
    return FileResponse(path=full_path, filename=safe_name)
