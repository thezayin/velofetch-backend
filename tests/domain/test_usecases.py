import pytest

from velofetch.domain.entities.errors import BlockedDomainError, JobNotFoundError
from velofetch.domain.entities.media import (
    ContactSubmission,
    DownloadJob,
    JobStatus,
    MediaItem,
    PageScanResult,
    Platform,
)
from velofetch.domain.repo.interfaces import (
    ComplianceRepository,
    ContactRepository,
    DownloadQueueRepository,
    MediaExtractorRepository,
)
from velofetch.domain.usecase.inspect_url import InspectUrlUseCaseImpl
from velofetch.domain.usecase.prepare_download import PrepareDownloadUseCaseImpl
from velofetch.domain.usecase.submit_contact import SubmitContactUseCaseImpl


class FakeComplianceRepo(ComplianceRepository):
    def __init__(self, blocked: bool = False) -> None:
        self._blocked = blocked

    async def is_blocked(self, url: str) -> bool:
        return self._blocked


class FakeExtractorRepo(MediaExtractorRepository):
    async def inspect_url(self, url: str) -> PageScanResult:
        item = MediaItem(
            id="vid1", title="Test Clip", source_url=url, platform=Platform.TIKTOK
        )
        return PageScanResult(
            source_url=url,
            platform=Platform.TIKTOK,
            is_multi_video=False,
            items=(item,),
        )


class FakeQueueRepo(DownloadQueueRepository):
    def __init__(self) -> None:
        self._jobs: dict[str, DownloadJob] = {}

    async def enqueue_download(self, source_url: str, format_id: str) -> DownloadJob:
        job = DownloadJob(
            job_id="job-123",
            source_url=source_url,
            format_id=format_id,
            status=JobStatus.QUEUED,
        )
        self._jobs[job.job_id] = job
        return job

    async def enqueue_batch_download(
        self, source_urls: list[str], format_id: str
    ) -> DownloadJob:
        job = DownloadJob(
            job_id="batch-999",
            source_url=source_urls[0],
            format_id=format_id,
            status=JobStatus.QUEUED,
        )
        self._jobs[job.job_id] = job
        return job

    async def get_job_status(self, job_id: str) -> DownloadJob | None:
        return self._jobs.get(job_id)


class FakeContactRepo(ContactRepository):
    def __init__(self) -> None:
        self.saved: list[ContactSubmission] = []

    async def save_submission(self, submission: ContactSubmission) -> str:
        self.saved.append(submission)
        return "msg-001"


@pytest.mark.asyncio
async def test_inspect_url_succeeds_when_allowed() -> None:
    usecase = InspectUrlUseCaseImpl(
        FakeComplianceRepo(blocked=False), FakeExtractorRepo()
    )
    result = await usecase.execute("  https://tiktok.com/@demo/video/1  ")
    assert result.platform == Platform.TIKTOK
    assert len(result.items) == 1


@pytest.mark.asyncio
async def test_inspect_url_rejects_dmca_blocked_domain() -> None:
    usecase = InspectUrlUseCaseImpl(
        FakeComplianceRepo(blocked=True), FakeExtractorRepo()
    )
    with pytest.raises(BlockedDomainError):
        await usecase.execute("https://blocked-site.com/video")


@pytest.mark.asyncio
async def test_prepare_download_and_missing_job() -> None:
    queue_repo = FakeQueueRepo()
    usecase = PrepareDownloadUseCaseImpl(FakeComplianceRepo(blocked=False), queue_repo)

    job = await usecase.enqueue("https://tiktok.com/@demo/video/1", "1080p")
    assert job.status == JobStatus.QUEUED

    batch_job = await usecase.enqueue_batch(
        ["https://tiktok.com/@demo/video/1", "https://tiktok.com/@demo/video/2"],
        "1080p",
    )
    assert batch_job.job_id == "batch-999"

    fetched = await usecase.get_status(job.job_id)
    assert fetched.job_id == "job-123"

    with pytest.raises(JobNotFoundError):
        await usecase.get_status("does-not-exist")


@pytest.mark.asyncio
async def test_submit_contact_normalizes_and_timestamps() -> None:
    repo = FakeContactRepo()
    usecase = SubmitContactUseCaseImpl(repo)
    record_id = await usecase.execute(" Zain ", " TEST@Example.COM ", " Hello! ")

    assert record_id == "msg-001"
    assert repo.saved[0].email == "test@example.com"
    assert repo.saved[0].consent_timestamp.tzinfo is not None
