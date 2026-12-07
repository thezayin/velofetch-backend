from abc import ABC, abstractmethod

from velofetch.domain.entities.errors import BlockedDomainError
from velofetch.domain.entities.media import PageScanResult
from velofetch.domain.repo.interfaces import (
    ComplianceRepository,
    MediaExtractorRepository,
)


class InspectUrlUseCase(ABC):
    @abstractmethod
    async def execute(self, raw_url: str) -> PageScanResult:
        """Validate compliance and extract video metadata for a URL."""


class InspectUrlUseCaseImpl(InspectUrlUseCase):
    def __init__(
        self,
        compliance_repo: ComplianceRepository,
        extractor_repo: MediaExtractorRepository,
    ) -> None:
        self._compliance_repo = compliance_repo
        self._extractor_repo = extractor_repo

    async def execute(self, raw_url: str) -> PageScanResult:
        cleaned_url = raw_url.strip()
        if await self._compliance_repo.is_blocked(cleaned_url):
            raise BlockedDomainError(
                "This URL or domain is restricted due to a DMCA notice."
            )
        return await self._extractor_repo.inspect_url(cleaned_url)
