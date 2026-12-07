from typing import Any

from fastapi.testclient import TestClient

from velofetch.domain.entities.media import (
    DownloadJob,
    JobStatus,
    MediaItem,
    PageScanResult,
    Platform,
)
from velofetch.domain.usecase.inspect_url import InspectUrlUseCase
from velofetch.domain.usecase.prepare_download import PrepareDownloadUseCase
from velofetch.main import create_app
from velofetch.presentation.routes.api_v1 import (
    get_download_usecase,
    get_inspect_usecase,
)
from velofetch.utils.config import Settings, get_settings
from velofetch.utils.telemetry import RATE_LIMIT_REJECTIONS


class _InMemoryZSetPipeline:
    def __init__(self, store: dict[str, dict[str, float]]) -> None:
        self._store = store
        self._ops: list[tuple[str, tuple[Any, ...]]] = []

    def zremrangebyscore(
        self, key: str, min_score: float, max_score: float
    ) -> "_InMemoryZSetPipeline":
        self._ops.append(("zremrangebyscore", (key, min_score, max_score)))
        return self

    def zadd(self, key: str, mapping: dict[str, float]) -> "_InMemoryZSetPipeline":
        self._ops.append(("zadd", (key, mapping)))
        return self

    def zcard(self, key: str) -> "_InMemoryZSetPipeline":
        self._ops.append(("zcard", (key,)))
        return self

    def zrange(
        self, key: str, start: int, end: int, withscores: bool = False
    ) -> "_InMemoryZSetPipeline":
        self._ops.append(("zrange", (key, start, end, withscores)))
        return self

    def pexpire(self, key: str, ms: int) -> "_InMemoryZSetPipeline":
        self._ops.append(("pexpire", (key, ms)))
        return self

    async def execute(self) -> list[Any]:
        results: list[Any] = []
        for op, args in self._ops:
            if op == "zremrangebyscore":
                key, min_s, max_s = args
                bucket = self._store.setdefault(key, {})
                removed = [m for m, s in bucket.items() if min_s <= s <= max_s]
                for m in removed:
                    del bucket[m]
                results.append(len(removed))
            elif op == "zadd":
                key, mapping = args
                bucket = self._store.setdefault(key, {})
                bucket.update(mapping)
                results.append(len(mapping))
            elif op == "zcard":
                (key,) = args
                results.append(len(self._store.get(key, {})))
            elif op == "zrange":
                key, start, end, withscores = args
                items = sorted(self._store.get(key, {}).items(), key=lambda kv: kv[1])
                sliced = items[start : (None if end == -1 else end + 1)]
                results.append(sliced if withscores else [m for m, _ in sliced])
            elif op == "pexpire":
                results.append(True)
        self._ops.clear()
        return results


class _FakeSlidingWindowRedis:
    def __init__(self) -> None:
        self.store: dict[str, dict[str, float]] = {}

    def pipeline(self, transaction: bool = True) -> _InMemoryZSetPipeline:
        return _InMemoryZSetPipeline(self.store)

    async def zrem(self, key: str, *members: str) -> int:
        bucket = self.store.get(key, {})
        removed = 0
        for m in members:
            if m in bucket:
                del bucket[m]
                removed += 1
        return removed


class _StubInspect(InspectUrlUseCase):
    async def execute(self, raw_url: str) -> PageScanResult:
        return PageScanResult(
            source_url=raw_url,
            platform=Platform.YOUTUBE,
            is_multi_video=False,
            items=(
                MediaItem(
                    id="v1",
                    title="Demo",
                    source_url=raw_url,
                    platform=Platform.YOUTUBE,
                ),
            ),
        )


class _StubDownload(PrepareDownloadUseCase):
    async def enqueue(self, source_url: str, format_id: str) -> DownloadJob:
        return DownloadJob(
            job_id="job-rl-1",
            source_url=source_url,
            format_id=format_id,
            status=JobStatus.QUEUED,
            stage="queued",
            progress=0,
        )

    async def enqueue_batch(
        self, source_urls: list[str], format_id: str
    ) -> DownloadJob:
        raise NotImplementedError

    async def get_status(self, job_id: str) -> DownloadJob:
        raise NotImplementedError


def test_sliding_window_rate_limit_enforced_on_inspect_and_download() -> None:
    app = create_app()
    app.state.redis = _FakeSlidingWindowRedis()
    app.dependency_overrides[get_settings] = lambda: Settings(
        app_env="test",
        turnstile_secret_key="",
        rate_limit_inspect_per_minute=2,
        rate_limit_download_per_minute=1,
    )
    app.dependency_overrides[get_inspect_usecase] = lambda: _StubInspect()
    app.dependency_overrides[get_download_usecase] = lambda: _StubDownload()

    inspect_before = RATE_LIMIT_REJECTIONS.labels(
        endpoint="/api/v1/inspect"
    )._value.get()
    download_before = RATE_LIMIT_REJECTIONS.labels(
        endpoint="/api/v1/download"
    )._value.get()
    client = TestClient(app)

    # /inspect allows 2 requests, blocks 3rd with 429 + Retry-After
    r1 = client.post("/api/v1/inspect", json={"url": "https://youtube.com/watch?v=1"})
    assert r1.status_code == 200
    assert r1.headers["X-RateLimit-Limit"] == "2"
    assert r1.headers["X-RateLimit-Remaining"] == "1"

    r2 = client.post("/api/v1/inspect", json={"url": "https://youtube.com/watch?v=1"})
    assert r2.status_code == 200
    assert r2.headers["X-RateLimit-Remaining"] == "0"

    r3 = client.post("/api/v1/inspect", json={"url": "https://youtube.com/watch?v=1"})
    assert r3.status_code == 429
    assert int(r3.headers["Retry-After"]) >= 1
    assert r3.headers["X-RateLimit-Remaining"] == "0"

    # /download has independent bucket (1/min), allows 1st, blocks 2nd
    d1 = client.post(
        "/api/v1/download", json={"source_url": "https://youtube.com/watch?v=1"}
    )
    assert d1.status_code == 200
    assert d1.headers["X-RateLimit-Remaining"] == "0"

    d2 = client.post(
        "/api/v1/download", json={"source_url": "https://youtube.com/watch?v=1"}
    )
    assert d2.status_code == 429
    assert int(d2.headers["Retry-After"]) >= 1

    assert (
        RATE_LIMIT_REJECTIONS.labels(endpoint="/api/v1/inspect")._value.get()
        == inspect_before + 1.0
    )
    assert (
        RATE_LIMIT_REJECTIONS.labels(endpoint="/api/v1/download")._value.get()
        == download_before + 1.0
    )
