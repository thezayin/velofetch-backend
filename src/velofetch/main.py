import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from velofetch.data.datasources.firebase_client import init_firestore_client
from velofetch.data.datasources.worker import run_worker_loop
from velofetch.presentation.routes.admin_dlq import router as admin_dlq_router
from velofetch.presentation.routes.api_v1 import router as v1_router
from velofetch.utils.config import get_settings
from velofetch.utils.logger import configure_logging, get_logger
from velofetch.utils.telemetry import get_tmp_disk_usage_percent, init_observability

log = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    worker_redis = Redis.from_url(settings.redis_url, decode_responses=True)
    app.state.redis = redis
    app.state.firestore = init_firestore_client(settings)

    worker_task = asyncio.create_task(run_worker_loop(redis_client=worker_redis))
    log.info("velofetch_api_started", env=settings.app_env)
    try:
        yield
    finally:
        worker_task.cancel()
        with suppress(asyncio.CancelledError):
            await worker_task
        await worker_redis.aclose()
        await redis.aclose()
        log.info("velofetch_api_stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if settings.debug else settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    init_observability(app, settings)
    app.include_router(v1_router)
    app.include_router(admin_dlq_router)

    @app.get("/health")
    async def health_check() -> dict[str, Any]:
        disk_pct = get_tmp_disk_usage_percent(settings.tmp_download_dir)
        return {
            "status": "degraded" if disk_pct > 85.0 else "ok",
            "tmp_disk_used_percent": disk_pct,
        }

    return app


app = create_app()
