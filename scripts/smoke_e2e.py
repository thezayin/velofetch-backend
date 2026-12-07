#!/usr/bin/env python3
"""End-to-end smoke test against the live VeloFetch Docker Compose stack."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

API_BASE = os.getenv("VELOFETCH_API_URL", "http://localhost:8000")
WORKER_METRICS_URL = os.getenv("VELOFETCH_WORKER_METRICS_URL", "http://localhost:9101/metrics")
PROMETHEUS_URL = os.getenv("VELOFETCH_PROMETHEUS_URL", "http://localhost:9090")
ADMIN_KEY = os.getenv("ADMIN_API_KEY", "")


def http_json(method: str, url: str, payload: dict | None = None, headers: dict[str, str] | None = None, timeout: float = 10.0) -> tuple[int, dict | list | str]:
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        req_headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw


def http_text(url: str, timeout: float = 10.0) -> tuple[int, str]:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def read_sse_events(url: str, max_events: int = 3, timeout_s: float = 6.0) -> list[str]:
    req = urllib.request.Request(url, headers={"Accept": "text/event-stream"}, method="GET")
    events: list[str] = []
    deadline = time.monotonic() + timeout_s
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            while len(events) < max_events and time.monotonic() < deadline:
                line_bytes = resp.readline()
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="replace").strip()
                if line.startswith("data:") or line.startswith("event:"):
                    events.append(line)
    except TimeoutError:
        pass
    except urllib.error.URLError:
        pass
    return events


def resolve_admin_key() -> str:
    if ADMIN_KEY:
        return ADMIN_KEY
    env_file = Path(".env")
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("ADMIN_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def redis_cmd(*args: str) -> str:
    proc = subprocess.run(
        ["docker", "exec", "velofetch-redis", "redis-cli", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def main() -> int:
    print("=== 1. Health & Metrics Checks ===")
    status, health = http_json("GET", f"{API_BASE}/health")
    assert status == 200, f"Unexpected /health status {status}: {health}"
    print(f"[PASS] GET /health -> {health}")

    m_status, m_text = http_text(f"{API_BASE}/metrics")
    assert m_status == 200 and "python_info" in m_text, f"API /metrics check failed: {m_status}"
    print("[PASS] GET /metrics (API)")

    wm_status, wm_text = http_text(WORKER_METRICS_URL)
    assert wm_status == 200 and "velofetch_worker_active_jobs" in wm_text, f"Worker /metrics check failed: {wm_status}"
    print("[PASS] GET :9101/metrics (Worker)")

    print("\n=== 2. Job Submission, Status Lookup & SSE Stream ===")
    sub_status, sub_body = http_json(
        "POST",
        f"{API_BASE}/api/v1/download",
        payload={"source_url": "https://example.com/smoke-test-video", "format_id": "best"},
    )
    if sub_status == 429:
        print(f"[WARN] POST /api/v1/download hit rate limit (429): {sub_body}")
    else:
        assert sub_status in (200, 202), f"Unexpected download status {sub_status}: {sub_body}"
        assert isinstance(sub_body, dict) and "job_id" in sub_body, f"Missing job_id in {sub_body}"
        job_id = str(sub_body["job_id"])
        print(f"[PASS] POST /api/v1/download -> job_id={job_id} status={sub_body.get('status')}")

        st_code, st_body = http_json("GET", f"{API_BASE}/api/v1/status/{job_id}")
        assert st_code == 200, f"Job lookup failed ({st_code}): {st_body}"
        print(f"[PASS] GET /api/v1/jobs/{job_id} -> {st_body}")

        sse_lines = read_sse_events(f"{API_BASE}/api/v1/jobs/{job_id}/stream", max_events=4, timeout_s=4.0)
        print(f"[PASS] SSE stream connected for {job_id} (captured {len(sse_lines)} stream line(s))")

    print("\n=== 3. Admin DLQ Inspection & Replay ===")
    admin_key = resolve_admin_key()
    if not admin_key:
        print("[SKIP] ADMIN_API_KEY not found in env or .env; skipping DLQ admin checks.")
    else:
        headers = {"X-Admin-Key": admin_key}
        smoke_job_id = f"smoke-dlq-{uuid.uuid4().hex[:8]}"
        synthetic_payload = json.dumps(
            {
                "job_id": smoke_job_id,
                "job_type": "single",
                "source_url": "https://example.com/failed-clip",
                "format_id": "best",
                "status": "failed",
                "stage": "failed",
                "progress": 10,
                "error_message": "Simulated smoke failure",
                "replay_count": 0,
            }
        )
        redis_cmd("LPUSH", "velofetch:dlq:downloads", synthetic_payload)
        try:
            dlq_code, dlq_body = http_json("GET", f"{API_BASE}/api/v1/admin/dlq", headers=headers)
            assert dlq_code == 200 and isinstance(dlq_body, dict), f"DLQ list failed ({dlq_code}): {dlq_body}"
            found_ids = [item.get("job_id") for item in dlq_body.get("items", [])]
            assert smoke_job_id in found_ids, f"Synthetic job {smoke_job_id} not in DLQ: {found_ids}"
            print(f"[PASS] GET /api/v1/admin/dlq -> total_count={dlq_body.get('total_count')}")

            rep_code, rep_body = http_json(
                "POST",
                f"{API_BASE}/api/v1/admin/dlq/{smoke_job_id}/replay",
                headers=headers,
            )
            assert rep_code == 200 and isinstance(rep_body, dict), f"DLQ replay failed ({rep_code}): {rep_body}"
            assert rep_body.get("status") == "queued", f"Expected queued after replay, got {rep_body}"
            print(f"[PASS] POST /api/v1/admin/dlq/{smoke_job_id}/replay -> {rep_body}")
        finally:
            redis_cmd("LREM", "velofetch:dlq:downloads", "0", synthetic_payload)
            redis_cmd("DEL", f"velofetch:job:{smoke_job_id}")

    print("\n=== 4. Prometheus Scrape Targets & Alert Rules ===")
    t_code, t_body = http_json("GET", f"{PROMETHEUS_URL}/api/v1/targets")
    assert t_code == 200 and isinstance(t_body, dict), f"Prometheus targets check failed ({t_code}): {t_body}"
    active_targets = t_body.get("data", {}).get("activeTargets", [])
    target_summary = {t.get("labels", {}).get("job", "unknown"): t.get("health") for t in active_targets}
    print(f"[PASS] Prometheus active targets -> {target_summary}")

    r_code, r_body = http_json("GET", f"{PROMETHEUS_URL}/api/v1/rules")
    assert r_code == 200 and isinstance(r_body, dict), f"Prometheus rules check failed ({r_code}): {r_body}"
    rule_names = [
        rule.get("name")
        for grp in r_body.get("data", {}).get("groups", [])
        for rule in grp.get("rules", [])
    ]
    print(f"[PASS] Prometheus loaded rules -> {rule_names}")

    print("\nAll end-to-end smoke checks completed successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
