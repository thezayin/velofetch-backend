import hashlib
import hmac
import math
import time
import uuid
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Annotated, Any

import httpx
from fastapi import Depends, Header, HTTPException, Request, Response, status
from redis.asyncio import Redis

from velofetch.utils.config import Settings, get_settings
from velofetch.utils.logger import get_logger
from velofetch.utils.telemetry import RATE_LIMIT_REJECTIONS

log = get_logger(__name__)

_WINDOW_MS = 60_000


def hash_client_ip(request: Request) -> str:
    """GDPR-safe daily-salted SHA-256 hash so raw IPs are never stored in Redis or logs."""
    forwarded = request.headers.get("cf-connecting-ip") or request.headers.get(
        "x-forwarded-for"
    )
    raw_ip = (
        forwarded.split(",")[0].strip()
        if forwarded
        else (request.client.host if request.client else "unknown")
    )
    daily_salt = datetime.now(UTC).strftime("%Y-%m-%d")
    return hashlib.sha256(f"{daily_salt}:{raw_ip}".encode()).hexdigest()[:16]


async def verify_turnstile(token: str | None, settings: Settings) -> None:
    """Verify Cloudflare Turnstile token in production; bypass when secret is unset in dev."""
    if not settings.turnstile_secret_key:
        return
    if not token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Bot verification token is required.",
        )

    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.post(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data={"secret": settings.turnstile_secret_key, "response": token},
        )
        data = resp.json()
        if not data.get("success"):
            log.warning(
                "turnstile_verification_failed", error_codes=data.get("error-codes")
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bot verification failed. Please refresh and try again.",
            )


def rate_limiter(
    limit_per_minute: int | None = None,
    setting_attr: str | None = None,
) -> Callable[..., Coroutine[Any, Any, None]]:
    """Per-IP Redis sorted-set sliding-window rate limiter (60-second window)."""

    async def _dependency(
        request: Request,
        response: Response,
        settings: Annotated[Settings, Depends(get_settings)],
    ) -> None:
        effective_limit = (
            getattr(settings, setting_attr)
            if setting_attr and hasattr(settings, setting_attr)
            else (limit_per_minute if limit_per_minute is not None else 15)
        )
        redis: Redis | None = getattr(request.app.state, "redis", None)
        if redis is None or effective_limit <= 0:
            return

        ip_hash = hash_client_ip(request)
        key = f"velofetch:rl:sw:{request.url.path}:{ip_hash}"
        now_ms = int(time.time() * 1000)
        window_start_ms = now_ms - _WINDOW_MS
        member = f"{now_ms}:{uuid.uuid4().hex[:8]}"

        pipe = redis.pipeline(transaction=True)
        pipe.zremrangebyscore(key, 0, window_start_ms)
        pipe.zadd(key, {member: now_ms})
        pipe.zcard(key)
        pipe.zrange(key, 0, 0, withscores=True)
        pipe.pexpire(key, _WINDOW_MS + 1000)
        results = await pipe.execute()

        current_count = int(results[2])
        oldest_entries: list[tuple[str, float]] = results[3]

        if current_count > effective_limit:
            # Remove the rejected request timestamp so blocked retries do not extend lockout
            await redis.zrem(key, member)
            oldest_ms = int(oldest_entries[0][1]) if oldest_entries else now_ms
            retry_after_s = max(1, math.ceil((oldest_ms + _WINDOW_MS - now_ms) / 1000))
            RATE_LIMIT_REJECTIONS.labels(endpoint=request.url.path).inc()
            log.warning(
                "rate_limit_exceeded",
                path=request.url.path,
                ip_hash=ip_hash,
                limit=effective_limit,
                retry_after_s=retry_after_s,
            )
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please wait a minute and try again.",
                headers={
                    "Retry-After": str(retry_after_s),
                    "X-RateLimit-Limit": str(effective_limit),
                    "X-RateLimit-Remaining": "0",
                },
            )

        remaining = max(0, effective_limit - current_count)
        response.headers["X-RateLimit-Limit"] = str(effective_limit)
        response.headers["X-RateLimit-Remaining"] = str(remaining)

    return _dependency


async def require_admin_key(
    settings: Annotated[Settings, Depends(get_settings)],
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> None:
    """Protect administrative endpoints with a constant-time X-Admin-Key check."""
    if not settings.admin_api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin API key is not configured on this server.",
        )
    if not x_admin_key or not hmac.compare_digest(x_admin_key, settings.admin_api_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Admin-Key header.",
        )
