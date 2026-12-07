from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class Platform(StrEnum):
    TIKTOK = "tiktok"
    INSTAGRAM = "instagram"
    YOUTUBE = "youtube"
    FACEBOOK = "facebook"
    TWITTER = "twitter"
    GENERIC = "generic"


class JobStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class MediaFormat:
    format_id: str
    quality_label: str  # e.g., "1080p HD (No Watermark)", "Audio MP3"
    ext: str  # "mp4", "mp3", "webm"
    has_video: bool
    has_audio: bool
    is_watermark_free: bool = False
    filesize_bytes: int | None = None


@dataclass(frozen=True, slots=True)
class MediaItem:
    id: str
    title: str
    source_url: str
    platform: Platform
    thumbnail_url: str | None = None
    author: str | None = None
    duration_seconds: int | None = None
    formats: tuple[MediaFormat, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class PageScanResult:
    source_url: str
    platform: Platform
    is_multi_video: bool
    items: tuple[MediaItem, ...]


@dataclass(frozen=True, slots=True)
class DownloadJob:
    job_id: str
    source_url: str
    format_id: str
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


@dataclass(frozen=True, slots=True)
class ContactSubmission:
    name: str
    email: str
    message: str
    consent_timestamp: datetime
