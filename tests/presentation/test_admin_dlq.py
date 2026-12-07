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
