from abc import ABC, abstractmethod

from velofetch.domain.entities.errors import BlockedDomainError, JobNotFoundError
from velofetch.domain.entities.media import DownloadJob
from velofetch.domain.repo.interfaces import (
    ComplianceRepository,
    DownloadQueueRepository,
)


class PrepareDownloadUseCase(ABC):
    @abstractmethod
    async def enqueue(self, source_url: str, format_id: str) -> DownloadJob:
        """Check compliance and enqueue a single background download job."""

    @abstractmethod
    async def enqueue_batch(
        self, source_urls: list[str], format_id: str
    ) -> DownloadJob:
        """Check compliance for all URLs and enqueue a batch ZIP download job."""

    @abstractmethod
    async def get_status(self, job_id: str) -> DownloadJob:
        """Return the current state of an existing download job."""


class PrepareDownloadUseCaseImpl(PrepareDownloadUseCase):
    def __init__(
        self,
        compliance_repo: ComplianceRepository,
        queue_repo: DownloadQueueRepository,
    ) -> None:
        self._compliance_repo = compliance_repo
        self._queue_repo = queue_repo

    async def enqueue(self, source_url: str, format_id: str) -> DownloadJob:
        cleaned_url = source_url.strip()
        if await self._compliance_repo.is_blocked(cleaned_url):
            raise BlockedDomainError(
                "This URL or domain is restricted due to a DMCA notice."
            )
        return await self._queue_repo.enqueue_download(cleaned_url, format_id)

    async def enqueue_batch(
        self, source_urls: list[str], format_id: str
    ) -> DownloadJob:
        cleaned_urls = [u.strip() for u in source_urls if u.strip()]
        for url in cleaned_urls:
            if await self._compliance_repo.is_blocked(url):
                raise BlockedDomainError(
                    f"URL '{url}' is restricted due to a DMCA notice."
                )
        return await self._queue_repo.enqueue_batch_download(cleaned_urls, format_id)

    async def get_status(self, job_id: str) -> DownloadJob:
        job = await self._queue_repo.get_job_status(job_id)
        if job is None:
            raise JobNotFoundError(
                f"Download job '{job_id}' was not found or has expired."
            )
        return job
