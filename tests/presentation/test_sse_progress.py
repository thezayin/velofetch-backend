import json
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient

from velofetch.domain.entities.media import DownloadJob, JobStatus
from velofetch.domain.usecase.prepare_download import PrepareDownloadUseCase
from velofetch.main import create_app
from velofetch.presentation.routes.api_v1 import get_download_usecase


class _FakePubSub:
    def __init__(self, messages: list[dict[str, Any]]) -> None:
        self._messages = list(messages)
        self.subscribed_channel: str | None = None
        self.closed = False

    async def subscribe(self, channel: str) -> None:
        self.subscribed_channel = channel

    async def get_message(
        self, ignore_subscribe_messages: bool = True, timeout: float = 5.0
    ) -> dict[str, Any] | None:
        if not self._messages:
            return None
        payload = self._messages.pop(0)
        return {"type": "message", "data": json.dumps(payload).encode("utf-8")}

    async def unsubscribe(self, channel: str) -> None:
        return None

    async def aclose(self) -> None:
        self.closed = True


class _FakeRedis:
    def __init__(self, pubsub: _FakePubSub) -> None:
        self._pubsub = pubsub

    def pubsub(self) -> _FakePubSub:
        return self._pubsub


class _QueuedToReadyUseCase(PrepareDownloadUseCase):
    async def enqueue(self, source_url: str, format_id: str) -> DownloadJob:
        raise NotImplementedError

    async def enqueue_batch(
        self, source_urls: list[str], format_id: str
    ) -> DownloadJob:
        raise NotImplementedError

    async def get_status(self, job_id: str) -> DownloadJob:
        return DownloadJob(
            job_id=job_id,
            source_url="https://www.youtube.com/watch?v=jNQXAC9IVRw",
            format_id="bestvideo+bestaudio/best",
            status=JobStatus.QUEUED,
            stage="queued",
            progress=0,
            downloaded_bytes=None,
            total_bytes=None,
            upload_bytes=None,
        )


def test_sse_stream_emits_byte_metrics_from_queued_to_ready() -> None:
    job_id = "job-bytes-e2e"
    pub_sub_events = [
        {
            "job_id": job_id,
            "status": "processing",
            "stage": "downloading",
            "progress": 35,
            "downloaded_bytes": 262144,
            "total_bytes": 524288,
            "upload_bytes": None,
        },
        {
            "job_id": job_id,
            "status": "processing",
            "stage": "merging",
            "progress": 68,
            "downloaded_bytes": 524288,
            "total_bytes": 524288,
            "upload_bytes": None,
        },
        {
            "job_id": job_id,
            "status": "processing",
            "stage": "uploading",
            "progress": 85,
            "downloaded_bytes": 524288,
            "total_bytes": 524288,
            "upload_bytes": 262144,
        },
        {
            "job_id": job_id,
            "status": "ready",
            "stage": "ready",
            "progress": 100,
            "filename": "Me at the zoo.mp4",
            "download_url": "https://cdn.example.com/Me%20at%20the%20zoo.mp4",
            "expires_at": datetime.now(UTC).isoformat(),
            "downloaded_bytes": 524288,
            "total_bytes": 524288,
            "upload_bytes": 524288,
        },
    ]

    fake_pubsub = _FakePubSub(pub_sub_events)
    app = create_app()
    app.state.redis = _FakeRedis(fake_pubsub)
    app.dependency_overrides[get_download_usecase] = lambda: _QueuedToReadyUseCase()

    client = TestClient(app)
    with client.stream("GET", f"/api/v1/jobs/{job_id}/events") as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        raw_stream = "".join(resp.iter_text())

    frames = [
        json.loads(line[6:])
        for line in raw_stream.splitlines()
        if line.startswith("data: ")
    ]

    assert [f["stage"] for f in frames] == [
        "queued",
        "downloading",
        "merging",
        "uploading",
        "ready",
    ]
    assert [f["progress"] for f in frames] == [0, 35, 68, 85, 100]

    # Verify byte counters across stages
    assert frames[0]["downloaded_bytes"] is None
    assert frames[1]["downloaded_bytes"] == 262144
    assert frames[1]["total_bytes"] == 524288
    assert frames[2]["downloaded_bytes"] == 524288
    assert frames[3]["upload_bytes"] == 262144
    assert frames[4]["upload_bytes"] == 524288
    assert frames[4]["total_bytes"] == 524288
    assert frames[4]["filename"] == "Me at the zoo.mp4"
    assert fake_pubsub.subscribed_channel == f"velofetch:events:job:{job_id}"
    assert fake_pubsub.closed is True
