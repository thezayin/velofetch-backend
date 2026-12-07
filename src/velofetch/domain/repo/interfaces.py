from abc import ABC, abstractmethod

from velofetch.domain.entities.media import (
    ContactSubmission,
    DownloadJob,
    PageScanResult,
)


class ComplianceRepository(ABC):
    @abstractmethod
    async def is_blocked(self, url: str) -> bool:
        """Return True if the URL or root domain is DMCA-blocklisted."""


class MediaExtractorRepository(ABC):
    @abstractmethod
    async def inspect_url(self, url: str) -> PageScanResult:
        """Inspect a single video URL or multi-video webpage without downloading."""


class DownloadQueueRepository(ABC):
    @abstractmethod
    async def enqueue_download(self, source_url: str, format_id: str) -> DownloadJob:
        """Push a download + merge job onto the background queue."""

    @abstractmethod
    async def get_job_status(self, job_id: str) -> DownloadJob | None:
        """Fetch current status and signed R2 download URL for a job."""


class MediaStorageRepository(ABC):
    @abstractmethod
    async def store_and_sign(self, local_path: str, download_filename: str) -> str:
        """Upload finished media file to object storage and return a presigned download URL."""


class ContactRepository(ABC):
    @abstractmethod
    async def save_submission(self, submission: ContactSubmission) -> str:
        """Persist a GDPR-compliant contact message and return its record ID."""
