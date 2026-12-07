from fastapi.testclient import TestClient

from velofetch.domain.entities.media import MediaItem, PageScanResult, Platform
from velofetch.domain.usecase.inspect_url import InspectUrlUseCase
from velofetch.domain.usecase.submit_contact import SubmitContactUseCase
from velofetch.main import create_app
from velofetch.presentation.routes.api_v1 import (
    get_contact_usecase,
    get_inspect_usecase,
)


class StubInspectUseCase(InspectUrlUseCase):
    async def execute(self, raw_url: str) -> PageScanResult:
        return PageScanResult(
            source_url=raw_url,
            platform=Platform.TIKTOK,
            is_multi_video=False,
            items=(
                MediaItem(
                    id="clip-99",
                    title="Sunset Timelapse",
                    source_url=raw_url,
                    platform=Platform.TIKTOK,
                ),
            ),
        )


class StubContactUseCase(SubmitContactUseCase):
    async def execute(self, name: str, email: str, message: str) -> str:
        return "contact-stub01"


def test_health_and_metrics_endpoints() -> None:
    app = create_app()
    client = TestClient(app)

    health = client.get("/health")
    assert health.status_code == 200
    assert "tmp_disk_used_percent" in health.json()

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "velofetch_extractions_total" in metrics.text


def test_inspect_and_contact_routes() -> None:
    app = create_app()
    app.dependency_overrides[get_inspect_usecase] = lambda: StubInspectUseCase()
    app.dependency_overrides[get_contact_usecase] = lambda: StubContactUseCase()
    client = TestClient(app)

    inspect_resp = client.post("/api/v1/inspect", json={"url": "https://tiktok.com/@user/video/99"})
    assert inspect_resp.status_code == 200
    assert inspect_resp.json()["items"][0]["id"] == "clip-99"

    bad_contact = client.post(
        "/api/v1/contact",
        json={"name": "Zain", "email": "zain@example.com", "message": "Hello!", "gdpr_consent": False},
    )
    assert bad_contact.status_code == 400

    ok_contact = client.post(
        "/api/v1/contact",
        json={"name": "Zain", "email": "zain@example.com", "message": "Hello!", "gdpr_consent": True},
    )
    assert ok_contact.status_code == 200
    assert ok_contact.json()["reference_id"] == "contact-stub01"
