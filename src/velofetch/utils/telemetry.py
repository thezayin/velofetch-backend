import os
import shutil

import sentry_sdk
from fastapi import FastAPI
from prometheus_client import Counter, Gauge, Histogram
from prometheus_fastapi_instrumentator import Instrumentator
from sentry_sdk.types import Event, Hint

from velofetch.utils.config import Settings

RATE_LIMIT_REJECTIONS = Counter(
    "velofetch_rate_limit_rejections_total",
    "Total HTTP 429 rate-limit rejections by endpoint",
    ["endpoint"],
)

ACTIVE_WORKER_JOBS = Gauge(
    "velofetch_worker_active_jobs",
    "Number of download jobs currently executing in the worker",
)

EXTRACTION_COUNTER = Counter(
    "velofetch_extractions_total",
    "Total extraction attempts by platform and status",
    ["platform", "outcome"],
)

DOWNLOAD_DURATION_SECONDS = Histogram(
    "velofetch_download_merge_seconds",
    "Time taken to download and FFmpeg-merge media",
    ["platform"],
    buckets=(0.5, 1.0, 2.5, 5.0, 10.0, 20.0, 45.0, 90.0),
)


def _scrub_sentry_event(event: Event, hint: Hint) -> Event | None:
    """Strip PII, user IPs, and sensitive headers before sending to Sentry."""
    req = event.get("request")
    if isinstance(req, dict):
        req.pop("cookies", None)
        req.pop("env", None)
        headers = req.get("headers")
        if isinstance(headers, dict):
            for sensitive in (
                "x-forwarded-for",
                "cf-connecting-ip",
                "authorization",
                "cookie",
            ):
                headers.pop(sensitive, None)
    event.pop("user", None)
    return event


def init_observability(app: FastAPI, settings: Settings) -> None:
    if settings.sentry_dsn:
        sentry_sdk.init(
            dsn=settings.sentry_dsn,
            environment=settings.app_env,
            traces_sample_rate=0.1,
            before_send=_scrub_sentry_event,
        )

    Instrumentator(
        should_group_status_codes=True,
        excluded_handlers=["/metrics", "/health"],
    ).instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)


def get_tmp_disk_usage_percent(tmp_dir: str) -> float:
    os.makedirs(tmp_dir, exist_ok=True)
    total, used, _ = shutil.disk_usage(tmp_dir)
    return round((used / total) * 100, 2) if total > 0 else 0.0
