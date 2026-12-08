import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from velofetch.data.datasources.worker import process_single_job


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.published: list[tuple[str, str]] = []
        self.lists: dict[str, list[str]] = {}

    async def setex(self, key: str, ttl: int, value: str) -> None:
        self.kv[key] = value

    async def publish(self, channel: str, message: str) -> None:
        self.published.append((channel, message))

    async def delete(self, key: str) -> None:
        self.kv.pop(key, None)

    async def lpush(self, key: str, value: str) -> int:
        self.lists.setdefault(key, []).insert(0, value)
        return len(self.lists[key])


class _FakeStorage:
    async def store_and_sign(
        self, local_path: str, friendly_name: str, progress_callback=None
    ) -> str:
        return f"https://cdn.example.com/{friendly_name}"


@pytest.mark.anyio
async def test_process_single_job_purges_partial_files_on_failure(tmp_path: Path) -> None:
    job_id = "job_fail_123"
    other_file = tmp_path / "job_other_999.mp4"
    other_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)

    class _FailingClient:
        def download_with_retry(self, source_url: str, extra_opts: dict) -> tuple[str, str]:
            (tmp_path / f"{job_id}.mp4.part").write_bytes(b"partial-data")
            (tmp_path / f"{job_id}.f137.mp4").write_bytes(b"unmerged-video")
            raise RuntimeError("Simulated mid-stream network reset")

    redis = _FakeRedis()
    settings = SimpleNamespace(
        tmp_download_dir=str(tmp_path),
        max_file_size_mb=500,
        r2_presigned_ttl_seconds=900,
    )
    payload = json.dumps(
        {
            "job_id": job_id,
            "job_type": "single",
            "source_url": "https://www.tiktok.com/@creator/video/1234567890",
            "format_id": "best",
        }
    )

    await process_single_job(
        redis=redis,  # type: ignore[arg-type]
        raw_payload=payload,
        settings=settings,  # type: ignore[arg-type]
        storage_repo=_FakeStorage(),  # type: ignore[arg-type]
        ytdlp_client=_FailingClient(),  # type: ignore[arg-type]
    )

    assert not (tmp_path / f"{job_id}.mp4.part").exists()
    assert not (tmp_path / f"{job_id}.f137.mp4").exists()
    assert other_file.exists()
    stored_job = json.loads(redis.kv[f"velofetch:job:{job_id}"])
    assert stored_job["status"] == "failed"


@pytest.mark.anyio
async def test_process_single_job_purges_sidecar_remnants_on_success(tmp_path: Path) -> None:
    job_id = "job_ok_456"
    other_file = tmp_path / "job_other_999.mp4"
    other_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)

    class _SuccessClient:
        def download_with_retry(self, source_url: str, extra_opts: dict) -> tuple[str, str]:
            final_mp4 = tmp_path / f"{job_id}.mp4"
            final_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
            (tmp_path / f"{job_id}.ytdl").write_text("remnant")
            return str(final_mp4), "Sample Video"

    redis = _FakeRedis()
    settings = SimpleNamespace(
        tmp_download_dir=str(tmp_path),
        max_file_size_mb=500,
        r2_presigned_ttl_seconds=900,
    )
    payload = json.dumps(
        {
            "job_id": job_id,
            "job_type": "single",
            "source_url": "https://www.tiktok.com/@creator/video/1234567890",
            "format_id": "best",
        }
    )

    await process_single_job(
        redis=redis,  # type: ignore[arg-type]
        raw_payload=payload,
        settings=settings,  # type: ignore[arg-type]
        storage_repo=_FakeStorage(),  # type: ignore[arg-type]
        ytdlp_client=_SuccessClient(),  # type: ignore[arg-type]
    )

    assert not (tmp_path / f"{job_id}.mp4").exists()
    assert not (tmp_path / f"{job_id}.ytdl").exists()
    assert other_file.exists()
    stored_job = json.loads(redis.kv[f"velofetch:job:{job_id}"])
    assert stored_job["status"] == "ready"
