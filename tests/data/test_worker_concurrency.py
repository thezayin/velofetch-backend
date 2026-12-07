import asyncio
from typing import Any

import pytest

from velofetch.data.datasources import worker
from velofetch.utils.telemetry import ACTIVE_WORKER_JOBS


class _FakeQueueRedis:
    def __init__(self, payloads: list[str]) -> None:
        self._items = [("velofetch:queue:downloads", p) for p in payloads]

    async def brpop(self, keys: list[str], timeout: int = 5) -> tuple[str, str] | None:
        if not self._items:
            await asyncio.sleep(0.01)
            return None
        return self._items.pop(0)

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_worker_processes_jobs_concurrently_up_to_semaphore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    in_flight = 0
    peak_in_flight = 0
    peak_gauge = 0.0
    started_event = asyncio.Event()

    async def _fake_process(
        redis: Any,
        payload: str,
        settings: Any,
        storage_repo: Any,
        ytdlp_client: Any,
    ) -> None:
        nonlocal in_flight, peak_in_flight, peak_gauge
        in_flight += 1
        peak_in_flight = max(peak_in_flight, in_flight)
        peak_gauge = max(peak_gauge, ACTIVE_WORKER_JOBS._value.get())
        if peak_in_flight >= 2:
            started_event.set()
        await asyncio.sleep(0.05)
        in_flight -= 1

    monkeypatch.setattr(worker, "process_single_job", _fake_process)
    fake_redis = _FakeQueueRedis(['{"job_id": "j1"}', '{"job_id": "j2"}'])

    assert ACTIVE_WORKER_JOBS._value.get() == 0.0
    await worker.run_worker_loop(max_iterations=2, redis_client=fake_redis)  # type: ignore[arg-type]

    assert started_event.is_set()
    assert peak_in_flight == 2
    assert peak_gauge == 2.0
    assert in_flight == 0
    assert ACTIVE_WORKER_JOBS._value.get() == 0.0
