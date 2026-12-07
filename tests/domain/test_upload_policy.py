from velofetch.domain.usecase.upload_policy import (
    LARGE_CHUNK_BYTES,
    MEDIUM_CHUNK_BYTES,
    MIN_S3_PART_BYTES,
    build_adaptive_upload_plan,
    compute_media_cache_key,
    normalize_media_url,
)


def test_adaptive_upload_plan_tiers() -> None:
    small = build_adaptive_upload_plan(12 * 1024 * 1024)
    assert small.use_multipart is False
    assert small.max_concurrency == 1
    assert small.estimated_parts == 1

    medium = build_adaptive_upload_plan(300 * 1024 * 1024)
    assert medium.use_multipart is True
    assert medium.chunk_size_bytes == MEDIUM_CHUNK_BYTES
    assert medium.chunk_size_bytes >= MIN_S3_PART_BYTES
    assert medium.estimated_parts == 12
    assert medium.max_concurrency == 4

    large = build_adaptive_upload_plan(1200 * 1024 * 1024)
    assert large.use_multipart is True
    assert large.chunk_size_bytes == LARGE_CHUNK_BYTES
    assert large.max_concurrency == 4


def test_url_normalization_and_cache_key_deduplication() -> None:
    url_a = "https://www.youtube.com/watch?v=abc123XYZ&si=tracking999&utm_source=share"
    url_b = "HTTPS://WWW.YOUTUBE.COM/watch?v=abc123XYZ"
    assert normalize_media_url(url_a) == normalize_media_url(url_b)
    assert compute_media_cache_key(url_a, "137+140") == compute_media_cache_key(
        url_b, "137+140"
    )
    assert compute_media_cache_key(url_a, "137+140") != compute_media_cache_key(
        url_a, "22"
    )
