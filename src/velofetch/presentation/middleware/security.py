import hashlib
from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import Annotated, cast

import httpx
from fastapi import Depends, HTTPException, Request, status
from redis.asyncio import Redis

from velofetch.utils.config import Settings, get_settings
from velofetch.utils.logger import get_logger

log = get_logger(__name__)


def hash_client_ip(request: Request) -> str:
    """GDPR-safe daily-salted SHA-256 hash so raw IPs are never stored in Redis or logs."""
    forwarded = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for")
    raw_ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "unknown")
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
            log.warning("turnstile_verification_failed", error_codes=data.get("error-codes"))
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bot verification failed. Please refresh and try again.",
            )


def rate_limiter(limit_per_minute: int = 15):
    async def _dependency(
        request: Request,
        settings: Annotated[Settings, Depends(get_settings)],
    ) -> None:
        redis: Redis | None = getattr(request.app.state, "redis", None)
        if redis is None:
            return
        ip_hash = hash_client_ip(request)
        key = f"velofetch:rl:{request.url.path}:{ip_hash}"
        count = await cast(Awaitable[int], redis.incr(key))
        if count == 1:
            await cast(Awaitable[bool], redis.expire(key, 60))
        if count > limit_per_minute:
            log.warning("rate_limit_exceeded", path=request.url.path, ip_hash=ip_hash)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please wait a minute and try again.",
            )

    return _dependency
