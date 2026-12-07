from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from velofetch.data.repo.queue_and_compliance_repo import (
    HybridComplianceRepositoryImpl,
    HybridContactRepositoryImpl,
)
from velofetch.domain.entities.media import ContactSubmission
from velofetch.utils.config import Settings


@pytest.mark.asyncio
async def test_hybrid_compliance_checks_redis_cache() -> None:
    redis = MagicMock()
    redis.sismember = AsyncMock(side_effect=[1, 0])

    repo = HybridComplianceRepositoryImpl(redis, firestore_db=None)
    assert await repo.is_blocked("https://dmca-domain.com/video") is True


@pytest.mark.asyncio
async def test_hybrid_contact_sanitizes_xss_and_writes_firestore() -> None:
    redis = MagicMock()
    redis.hset = AsyncMock(return_value=1)

    doc_ref = MagicMock()
    firestore_db = MagicMock()
    firestore_db.collection.return_value.document.return_value = doc_ref

    repo = HybridContactRepositoryImpl(redis, Settings(), firestore_db=firestore_db)
    submission = ContactSubmission(
        name="<b>Zain</b>",
        email="zain@example.com",
        message="<script>alert(1)</script>Help me",
        consent_timestamp=datetime.now(UTC),
    )
    record_id = await repo.save_submission(submission)

    assert record_id.startswith("contact-")
    doc_ref.set.assert_called_once()
    saved_dict = doc_ref.set.call_args[0][0]
    assert "<script>" not in saved_dict["message"]
    assert saved_dict["name"] == "Zain"
