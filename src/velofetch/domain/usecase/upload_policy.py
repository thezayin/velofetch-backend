import hashlib
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

MIN_S3_PART_BYTES = 5 * 1024 * 1024  # 5 MiB hard R2/S3 floor
SINGLE_PUT_THRESHOLD_BYTES = 50 * 1024 * 1024  # <= 50 MiB -> 1 Class A op
MEDIUM_FILE_THRESHOLD_BYTES = 500 * 1024 * 1024  # <= 500 MiB -> 25 MiB parts
MEDIUM_CHUNK_BYTES = 25 * 1024 * 1024
LARGE_CHUNK_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_CONCURRENCY = 4

_TRACKING_PARAMS = frozenset(
    {
        "si",
        "feature",
        "pp",
        "fbclid",
        "gclid",
        "igshid",
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
    }
)


@dataclass(frozen=True, slots=True)
class AdaptiveUploadPlan:
    use_multipart: bool
    multipart_threshold_bytes: int
    chunk_size_bytes: int
    max_concurrency: int
    estimated_parts: int


def build_adaptive_upload_plan(file_size_bytes: int) -> AdaptiveUploadPlan:
    """Select cost-optimal R2 transfer settings based on exact file size."""
    safe_size = max(0, file_size_bytes)

    if safe_size <= SINGLE_PUT_THRESHOLD_BYTES:
        return AdaptiveUploadPlan(
            use_multipart=False,
            multipart_threshold_bytes=SINGLE_PUT_THRESHOLD_BYTES + 1,
            chunk_size_bytes=max(safe_size, MIN_S3_PART_BYTES),
            max_concurrency=1,
            estimated_parts=1,
        )

    chunk_size = (
        MEDIUM_CHUNK_BYTES
        if safe_size <= MEDIUM_FILE_THRESHOLD_BYTES
        else LARGE_CHUNK_BYTES
    )
    chunk_size = max(chunk_size, MIN_S3_PART_BYTES)
    parts = max(2, (safe_size + chunk_size - 1) // chunk_size)
    concurrency = min(parts, DEFAULT_MAX_CONCURRENCY)

    return AdaptiveUploadPlan(
        use_multipart=True,
        multipart_threshold_bytes=SINGLE_PUT_THRESHOLD_BYTES,
        chunk_size_bytes=chunk_size,
        max_concurrency=concurrency,
        estimated_parts=parts,
    )


def normalize_media_url(raw_url: str) -> str:
    """Strip ephemeral tracking query params so identical videos share cache hits."""
    parsed = urlparse(raw_url.strip())
    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_PARAMS
    ]
    cleaned = parsed._replace(
        scheme=parsed.scheme.lower(),
        netloc=parsed.netloc.lower(),
        query=urlencode(filtered_query, doseq=True),
        fragment="",
    )
    return urlunparse(cleaned)


def compute_media_cache_key(source_url: str, format_id: str) -> str:
    """Deterministic SHA-256 cache key for (normalized_url, format_id)."""
    normalized = normalize_media_url(source_url)
    digest = hashlib.sha256(f"{normalized}::{format_id.strip()}".encode()).hexdigest()
    return f"velofetch:cache:media:{digest}"
