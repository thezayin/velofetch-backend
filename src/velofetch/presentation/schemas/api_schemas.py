from datetime import datetime

from pydantic import BaseModel, EmailStr, Field

from velofetch.domain.entities.media import JobStatus, Platform


class InspectRequest(BaseModel):
    url: str = Field(
        ..., min_length=5, max_length=2048, description="Video URL or page URL"
    )
    turnstile_token: str | None = Field(
        default=None, description="Cloudflare Turnstile token"
    )


class MediaFormatResponse(BaseModel):
    format_id: str
    quality_label: str
    ext: str
    has_video: bool
    has_audio: bool
    is_watermark_free: bool
    filesize_bytes: int | None = None


class MediaItemResponse(BaseModel):
    id: str
    title: str
    source_url: str
    platform: Platform
    thumbnail_url: str | None = None
    author: str | None = None
    duration_seconds: int | None = None
    formats: list[MediaFormatResponse]


class InspectResponse(BaseModel):
    source_url: str
    platform: Platform
    is_multi_video: bool
    count: int
    items: list[MediaItemResponse]


class DownloadRequest(BaseModel):
    source_url: str = Field(..., min_length=5, max_length=2048)
    format_id: str = Field(default="bestvideo+bestaudio/best", max_length=128)


class BatchDownloadRequest(BaseModel):
    source_urls: list[str] = Field(..., min_length=1, max_length=20)
    format_id: str = Field(default="bestvideo+bestaudio/best", max_length=128)


class DownloadJobResponse(BaseModel):
    job_id: str
    status: JobStatus
    download_url: str | None = None
    filename: str | None = None
    error_message: str | None = None
    expires_at: datetime | None = None
    stage: str | None = None
    progress: int | None = None
    downloaded_bytes: int | None = None
    total_bytes: int | None = None
    upload_bytes: int | None = None


class ContactRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    email: EmailStr
    message: str = Field(..., min_length=5, max_length=2000)
    gdpr_consent: bool = Field(..., description="Must be True to accept submission")
    turnstile_token: str | None = None


class ContactResponse(BaseModel):
    status: str = "received"
    reference_id: str


class PublicConfigResponse(BaseModel):
    ads_enabled: bool
    countdown_seconds: int
    max_file_size_mb: int
    supported_platforms: list[str]
