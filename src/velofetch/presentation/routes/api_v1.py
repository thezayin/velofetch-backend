import os
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse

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


def get_contact_usecase(request: Request, settings: SettingsDep) -> SubmitContactUseCase:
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
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if isinstance(exc, BlockedDomainError):
        raise HTTPException(
            status_code=status.HTTP_451_UNAVAILABLE_FOR_LEGAL_REASONS, detail=str(exc)
        ) from exc
    if isinstance(exc, JobNotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, ExtractionError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post(
    "/inspect",
    response_model=InspectResponse,
    dependencies=[Depends(rate_limiter(limit_per_minute=20))],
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
    dependencies=[Depends(rate_limiter(limit_per_minute=10))],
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
    )


@router.post(
    "/download/batch",
    response_model=DownloadJobResponse,
    dependencies=[Depends(rate_limiter(limit_per_minute=5))],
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
        supported_platforms=["tiktok", "instagram", "youtube", "facebook", "twitter", "generic"],
    )


@router.get("/files/{filename}", include_in_schema=False)
async def serve_local_dev_file(filename: str, settings: SettingsDep) -> FileResponse:
    """Serves temporary local files in development mode when R2 is not configured."""
    safe_name = os.path.basename(filename)
    full_path = os.path.join(settings.tmp_download_dir, safe_name)
    if not os.path.isfile(full_path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File expired or missing.")
    return FileResponse(path=full_path, filename=safe_name)
