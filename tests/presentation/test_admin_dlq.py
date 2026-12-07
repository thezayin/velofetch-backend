import json
from typing import Any

from fastapi.testclient import TestClient

from velofetch.main import create_app
from velofetch.utils.config import Settings, get_settings


class _FakeDlqRedis:
    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.kv: dict[str, str] = {}
        self.published: list[tuple[str, str]] = []

    async def llen(self, key: str) -> int:
        return len(self.lists.get(key, []))

    async def lrange(self, key: str, start: int, end: int) -> list[str]:
        items = self.lists.get(key, [])
        return items[start : (None if end == -1 else end + 1)]

    async def lrem(self, key: str, count: int, value: str) -> int:
        items = self.lists.get(key, [])
        if value in items:
            items.remove(value)
            return 1
        return 0

    async def lpush(self, key: str, *values: str) -> int:
        bucket = self.lists.setdefault(key, [])
        for v in values:
            bucket.insert(0, v)
        return len(bucket)

    async def rpop(self, key: str) -> str | None:
        bucket = self.lists.get(key, [])
        if not bucket:
            return None
        return bucket.pop()

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.lists:
                del self.lists[key]
                removed += 1
            if key in self.kv:
                del self.kv[key]
                removed += 1
        return removed

    async def setex(self, key: str, ttl: int, value: str) -> bool:
        self.kv[key] = value
        return True

    async def publish(self, channel: str, message: str) -> int:
        self.published.append((channel, message))
        return 1


def test_admin_dlq_requires_valid_admin_key() -> None:
    app = create_app()
    app.state.redis = _FakeDlqRedis()
    app.dependency_overrides[get_settings] = lambda: Settings(
        app_env="test",
        admin_api_key="super-secret-admin-key",
    )
    client = TestClient(app)

    unauth = client.get("/api/v1/admin/dlq")
    assert unauth.status_code == 401

    wrong = client.get("/api/v1/admin/dlq", headers={"X-Admin-Key": "wrong"})
    assert wrong.status_code == 401

    bulk_unauth = client.post("/api/v1/admin/dlq/replay-all")
    assert bulk_unauth.status_code == 401

    purge_unauth = client.delete("/api/v1/admin/dlq")
    assert purge_unauth.status_code == 401


def test_admin_dlq_inspect_and_replay_job() -> None:
    app = create_app()
    fake_redis = _FakeDlqRedis()
    failed_job: dict[str, Any] = {
        "job_id": "job-dlq-42",
        "job_type": "single",
        "source_url": "https://youtube.com/watch?v=abc",
        "format_id": "best",
        "status": "failed",
        "stage": "failed",
        "progress": 35,
        "error_message": "HTTP Error 429: Too Many Requests",
    }
    fake_redis.lists["velofetch:dlq:downloads"] = [json.dumps(failed_job)]

    app.state.redis = fake_redis
    app.dependency_overrides[get_settings] = lambda: Settings(
        app_env="test",
        admin_api_key="super-secret-admin-key",
    )
    client = TestClient(app)
    headers = {"X-Admin-Key": "super-secret-admin-key"}

    # 1. Inspect DLQ
    list_resp = client.get("/api/v1/admin/dlq", headers=headers)
    assert list_resp.status_code == 200
    body = list_resp.json()
    assert body["total_count"] == 1
    assert body["items"][0]["job_id"] == "job-dlq-42"
    assert body["items"][0]["error_message"] == "HTTP Error 429: Too Many Requests"

    # 2. Replay job
    replay_resp = client.post("/api/v1/admin/dlq/job-dlq-42/replay", headers=headers)
    assert replay_resp.status_code == 200
    replay_data = replay_resp.json()
    assert replay_data["job_id"] == "job-dlq-42"
    assert replay_data["status"] == "queued"
    assert replay_data["replay_count"] == 1

    # 3. Verify DLQ is now empty and active queue received reset payload
    assert fake_redis.lists["velofetch:dlq:downloads"] == []
    assert len(fake_redis.lists["velofetch:queue:downloads"]) == 1
    queued_payload = json.loads(fake_redis.lists["velofetch:queue:downloads"][0])
    assert queued_payload["status"] == "queued"
    assert queued_payload["error_message"] is None
    assert queued_payload["replay_count"] == 1


def test_admin_dlq_bulk_replay_and_purge() -> None:
    app = create_app()
    fake_redis = _FakeDlqRedis()
    job_1 = {
        "job_id": "job-1",
        "source_url": "https://youtube.com/watch?v=1",
        "status": "failed",
        "error_message": "Timeout",
        "replay_count": 0,
    }
    job_2 = {
        "job_id": "job-2",
        "source_url": "https://youtube.com/watch?v=2",
        "status": "failed",
        "error_message": "HTTP 503",
        "replay_count": 1,
    }
    # LPUSH order: newest at index 0 (job-2), oldest at tail (job-1)
    fake_redis.lists["velofetch:dlq:downloads"] = [
        json.dumps(job_2),
        json.dumps(job_1),
    ]

    app.state.redis = fake_redis
    app.dependency_overrides[get_settings] = lambda: Settings(
        app_env="test",
        admin_api_key="super-secret-admin-key",
    )
    client = TestClient(app)
    headers = {"X-Admin-Key": "super-secret-admin-key"}

    # 1. Bulk replay oldest-first (FIFO via RPOP)
    bulk_resp = client.post("/api/v1/admin/dlq/replay-all", headers=headers)
    assert bulk_resp.status_code == 200
    bulk_data = bulk_resp.json()
    assert bulk_data["replayed_count"] == 2
    assert bulk_data["job_ids"] == ["job-1", "job-2"]
    assert fake_redis.lists.get("velofetch:dlq:downloads", []) == []
    assert len(fake_redis.lists["velofetch:queue:downloads"]) == 2

    # 2. Seed two new failed items and purge the entire DLQ
    fake_redis.lists["velofetch:dlq:downloads"] = [
        json.dumps({"job_id": "job-3", "status": "failed"}),
        json.dumps({"job_id": "job-4", "status": "failed"}),
    ]
    purge_resp = client.delete("/api/v1/admin/dlq", headers=headers)
    assert purge_resp.status_code == 200
    purge_data = purge_resp.json()
    assert purge_data["purged_count"] == 2
    assert "velofetch:dlq:downloads" not in fake_redis.lists

    # 3. Purging an already empty DLQ returns 0 cleanly
    empty_purge = client.delete("/api/v1/admin/dlq", headers=headers)
    assert empty_purge.status_code == 200
    assert empty_purge.json()["purged_count"] == 0
